from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Callable

from .update_checker import UpdateInfo, UpdatePart
from mercury_app.i18n import tr


ProgressCallback = Callable[[int, int], None]


class UpdateDownloadError(RuntimeError):
    """Raised when an update package cannot be downloaded or verified."""


def download_update(info: UpdateInfo, *, progress_callback: ProgressCallback | None = None) -> Path:
    if info.download_parts:
        return _download_split_update(info, progress_callback=progress_callback)
    return _download_single_update(info, progress_callback=progress_callback)


def _download_single_update(info: UpdateInfo, *, progress_callback: ProgressCallback | None = None) -> Path:
    url = (info.download_url or "").strip()
    if not url:
        raise UpdateDownloadError(tr("更新信息中没有可下载的安装包链接。"))

    download_dir = _download_dir()
    download_dir.mkdir(parents=True, exist_ok=True)
    target = download_dir / _download_filename(info)
    partial = target.with_name(target.name + ".part")
    expected_sha256 = (info.sha256 or "").strip().lower()

    if target.exists() and expected_sha256 and _sha256_file(target) == expected_sha256:
        size = target.stat().st_size
        if progress_callback is not None:
            progress_callback(size, size)
        return target

    if partial.exists():
        partial.unlink()

    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream, */*",
            "User-Agent": f"Mercury-SMP-Updater/{info.current_version}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            total = int(response.headers.get("Content-Length") or 0)
            digest = hashlib.sha256()
            downloaded = 0
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback is not None:
                        progress_callback(downloaded, total)
    except urllib.error.HTTPError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(tr("下载安装包失败：服务器返回 HTTP {0}。", exc.code)) from exc
    except urllib.error.URLError as exc:
        _remove_quietly(partial)
        reason = getattr(exc, "reason", exc)
        raise UpdateDownloadError(tr("下载安装包失败：无法连接更新源：{0}", reason)) from exc
    except TimeoutError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(tr("下载安装包失败：连接超时。")) from exc
    except OSError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(tr("下载安装包失败：{0}", exc)) from exc

    actual_sha256 = digest.hexdigest()
    if expected_sha256 and actual_sha256 != expected_sha256:
        _remove_quietly(partial)
        raise UpdateDownloadError(
            tr("安装包校验失败：下载文件的 SHA256 与更新清单不一致。")
        )

    if target.exists():
        target.unlink()
    partial.replace(target)
    return target


def _download_split_update(info: UpdateInfo, *, progress_callback: ProgressCallback | None = None) -> Path:
    parts = tuple(info.download_parts)
    if not parts:
        raise UpdateDownloadError("Update manifest does not contain downloadable installer parts.")

    download_dir = _download_dir()
    download_dir.mkdir(parents=True, exist_ok=True)
    target = download_dir / _download_filename(info)
    partial = target.with_name(target.name + ".assembling")
    expected_sha256 = (info.sha256 or "").strip().lower()

    if target.exists() and expected_sha256 and _sha256_file(target) == expected_sha256:
        size = target.stat().st_size
        if progress_callback is not None:
            progress_callback(size, size)
        return target

    _remove_quietly(partial)
    part_paths = [
        download_dir / f"{target.name}.part{index:02d}"
        for index in range(1, len(parts) + 1)
    ]
    for part_path in part_paths:
        _remove_quietly(part_path)

    total_size = sum(max(0, int(part.size)) for part in parts)
    downloaded_before = 0
    try:
        for part, part_path in zip(parts, part_paths):
            _download_update_part(
                info,
                part,
                part_path,
                downloaded_before=downloaded_before,
                total_size=total_size,
                progress_callback=progress_callback,
            )
            downloaded_before += part_path.stat().st_size

        digest = hashlib.sha256()
        with partial.open("wb") as output:
            for part_path in part_paths:
                with part_path.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        output.write(chunk)
                        digest.update(chunk)

        actual_sha256 = digest.hexdigest()
        if expected_sha256 and actual_sha256 != expected_sha256:
            raise UpdateDownloadError("Update installer checksum mismatch after merging split assets.")

        if target.exists():
            target.unlink()
        partial.replace(target)
        if progress_callback is not None:
            size = target.stat().st_size
            progress_callback(size, size)
        return target
    except (OSError, UpdateDownloadError) as exc:
        _remove_quietly(partial)
        if isinstance(exc, UpdateDownloadError):
            raise
        raise UpdateDownloadError(f"Failed to merge split update assets: {exc}") from exc
    finally:
        for part_path in part_paths:
            _remove_quietly(part_path)


def _download_update_part(
    info: UpdateInfo,
    part: UpdatePart,
    target: Path,
    *,
    downloaded_before: int,
    total_size: int,
    progress_callback: ProgressCallback | None,
) -> None:
    url = (part.url or "").strip()
    if not url:
        raise UpdateDownloadError(f"Update part {part.name or target.name} has no download URL.")

    partial = target.with_name(target.name + ".download")
    _remove_quietly(partial)
    expected_sha256 = (part.sha256 or "").strip().lower()
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream, */*",
            "User-Agent": f"Mercury-SMP-Updater/{info.current_version}",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response_total = int(response.headers.get("Content-Length") or 0)
            effective_total = total_size if total_size > 0 else downloaded_before + response_total
            digest = hashlib.sha256()
            downloaded = 0
            with partial.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    handle.write(chunk)
                    digest.update(chunk)
                    downloaded += len(chunk)
                    if progress_callback is not None:
                        progress_callback(downloaded_before + downloaded, effective_total)
    except urllib.error.HTTPError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(f"Failed to download update part {part.name}: HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        _remove_quietly(partial)
        reason = getattr(exc, "reason", exc)
        raise UpdateDownloadError(f"Failed to download update part {part.name}: {reason}") from exc
    except TimeoutError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(f"Failed to download update part {part.name}: connection timed out.") from exc
    except OSError as exc:
        _remove_quietly(partial)
        raise UpdateDownloadError(f"Failed to download update part {part.name}: {exc}") from exc

    actual_sha256 = digest.hexdigest()
    if expected_sha256 and actual_sha256 != expected_sha256:
        _remove_quietly(partial)
        raise UpdateDownloadError(f"Update part checksum mismatch: {part.name}.")
    partial.replace(target)


def launch_update_and_exit(downloaded_exe: Path, download_page: str = "") -> None:
    exe_path = Path(downloaded_exe).resolve()
    if not exe_path.exists():
        raise UpdateDownloadError(tr("找不到已下载的安装包：{0}", exe_path))

    if getattr(sys, "frozen", False):
        _launch_replacement_script(exe_path, download_page)
    else:
        subprocess.Popen(
            [str(exe_path)],
            cwd=str(exe_path.parent),
            close_fds=True,
            creationflags=_windows_detached_flags(),
        )


def _download_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA")
        if base:
            return Path(base) / "MercurySMPAnalyzerZh" / "updates"
    return Path.home() / ".mercury_smp_analyzer_zh" / "updates"


def _download_filename(info: UpdateInfo) -> str:
    raw_name = (info.asset_name or "").strip() or "Mercury-SMP-Analyzer-zh-CN.exe"
    suffix = Path(raw_name).suffix or ".exe"
    version = re.sub(r"[^0-9A-Za-z._-]+", "_", info.latest_version or "update")
    return f"Mercury-SMP-Analyzer-zh-CN-v{version}{suffix}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _remove_quietly(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _append_update_log(path: Path, message: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(message + "\n")
    except OSError:
        pass


def _launch_replacement_script(downloaded_exe: Path, download_page: str = "") -> None:
    current_exe = Path(sys.executable).resolve()
    current_pid = os.getpid()
    script_dir = _download_dir()
    script_path = script_dir / f"apply_update_{current_pid}_{uuid.uuid4().hex}.ps1"
    ready_path = script_path.with_suffix(".ready")
    launcher_log = script_path.with_suffix(".log")
    log_path = script_dir / "apply_update.log"
    backup_path = current_exe.with_name(current_exe.name + ".old")
    try:
        script_dir.mkdir(parents=True, exist_ok=True)
        script_path.write_text(
            _replacement_script_text(
                current_exe, downloaded_exe, backup_path, log_path, current_pid, ready_path,
                download_page=download_page,
            ),
            encoding="utf-8-sig",
        )
    except OSError as exc:
        _append_update_log(log_path, f"launcher failed to prepare update script: {exc}")
        raise UpdateDownloadError(tr("无法准备更新程序，当前软件将保持打开：{0}", exc)) from exc
    _append_update_log(
        log_path,
        f"launcher prepared update script; old={current_exe} new={downloaded_exe} pid={current_pid}",
    )
    try:
        with launcher_log.open("ab") as output:
            process = subprocess.Popen(
                [
                    _powershell_executable(),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script_path),
                ],
                cwd=str(script_dir),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
                close_fds=True,
                creationflags=_windows_update_script_flags(),
                env=_windows_update_script_environment(),
            )
    except OSError as exc:
        _append_update_log(log_path, f"launcher failed to start update script: {exc}")
        raise UpdateDownloadError(f"Failed to launch update replacement script: {exc}") from exc

    # PowerShell can exit with code 0 without executing the script. Require an
    # acknowledgement before allowing the GUI to close, and retain diagnostics.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if ready_path.exists():
            _remove_quietly(ready_path)
            _append_update_log(log_path, f"update helper ready; pid={process.pid}")
            return
        if process.poll() is not None:
            break
        time.sleep(0.1)
    if process.poll() is None:
        try:
            process.terminate()
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            _append_update_log(log_path, f"helper cleanup failed: {exc}")
    _append_update_log(log_path, f"helper startup failed; exit={process.returncode}; log={launcher_log}")
    raise UpdateDownloadError(tr("更新程序未能启动，当前软件将保持打开。错误日志：{0}", launcher_log))


def _replacement_script_text(
    current_exe: Path,
    downloaded_exe: Path,
    backup_path: Path,
    log_path: Path,
    current_pid: int,
    ready_path: Path | None = None,
    download_page: str = "",
) -> str:
    def shown(text: str) -> str:
        # Inside a PowerShell double-quoted string: no quote, variable or escape characters.
        return text.translate({ord(char): None for char in '"$`'})

    failure = shown(tr("自动更新未完成，原软件已保留。请手动下载新版本替换原程序。"))
    address = shown(tr("下载地址："))
    opens = shown(tr("点击确定后将打开下载页面。"))
    title = shown(tr("软件更新失败"))
    return f"""$ErrorActionPreference = 'Stop'
$OldPath = {_ps_single_quoted(str(current_exe))}
$NewPath = {_ps_single_quoted(str(downloaded_exe))}
$BackupPath = {_ps_single_quoted(str(backup_path))}
$LogPath = {_ps_single_quoted(str(log_path))}
$OldProcessId = {int(current_pid)}
$ReadyPath = {_ps_single_quoted(str(ready_path)) if ready_path else "$null"}
$DownloadPage = {_ps_single_quoted(download_page)}
$StagePath = $OldPath + "." + $PID + ".updating"
$TargetDir = Split-Path -Parent $OldPath
$NewDir = Split-Path -Parent $NewPath

function Write-UpdateLog($Message) {{
    try {{
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss.fff'
        Add-Content -LiteralPath $LogPath -Value "$stamp $Message" -Encoding UTF8
    }} catch {{}}
}}

function Try-UnblockFile($Path) {{
    try {{
        if (Test-Path -LiteralPath $Path) {{
            Unblock-File -LiteralPath $Path -ErrorAction SilentlyContinue
            Write-UpdateLog ("unblocked " + $Path)
        }}
    }} catch {{
        Write-UpdateLog ("unblock failed for " + $Path + ": " + $_.Exception.Message)
    }}
}}

function Show-UpdateMessage($Message, $Title, $IconName) {{
    try {{
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
        $icon = [System.Windows.Forms.MessageBoxIcon]::Information
        if ($IconName -eq "Warning") {{
            $icon = [System.Windows.Forms.MessageBoxIcon]::Warning
        }} elseif ($IconName -eq "Error") {{
            $icon = [System.Windows.Forms.MessageBoxIcon]::Error
        }}
        [System.Windows.Forms.MessageBox]::Show(
            $Message,
            $Title,
            [System.Windows.Forms.MessageBoxButtons]::OK,
            $icon
        ) | Out-Null
    }} catch {{
        Write-UpdateLog "message box failed: $($_.Exception.Message)"
        try {{
            msg * $Message 2>$null
        }} catch {{}}
    }}
}}

function Set-PyInstallerRestartEnvironment() {{
    try {{
        $env:PYINSTALLER_RESET_ENVIRONMENT = "1"
        Get-ChildItem Env: | Where-Object {{ $_.Name -like "_PYI_*" }} | ForEach-Object {{
            try {{
                Remove-Item -LiteralPath ("Env:" + $_.Name) -ErrorAction SilentlyContinue
            }} catch {{}}
        }}
        Write-UpdateLog "prepared clean PyInstaller restart environment"
    }} catch {{
        Write-UpdateLog "prepare PyInstaller restart environment failed: $($_.Exception.Message)"
    }}
}}

function Start-UpdatedExecutable($Path, $WorkingDir) {{
    Set-PyInstallerRestartEnvironment
    Start-Sleep -Milliseconds 1200
    Start-Process -FilePath $Path -WorkingDirectory $WorkingDir -PassThru | Out-Null
    Write-UpdateLog ("restarted updated executable: " + $Path)
}}

Write-UpdateLog "apply update started; old=$OldPath new=$NewPath pid=$OldProcessId"
if ($ReadyPath) {{
    Set-Content -LiteralPath $ReadyPath -Value "ready" -Encoding ASCII
}}

try {{
    $process = Get-Process -Id $OldProcessId -ErrorAction SilentlyContinue
    if ($process) {{
        Write-UpdateLog "waiting for old process to exit"
        Wait-Process -InputObject $process -Timeout 60 -ErrorAction Stop
    }}
}} catch {{
    Write-UpdateLog "wait old process failed: $($_.Exception.Message)"
    exit 1
}}

try {{
    if (!(Test-Path -LiteralPath $NewPath)) {{
        throw "downloaded update is missing: $NewPath"
    }}
    Try-UnblockFile $NewPath
    $ExpectedHash = (Get-FileHash -LiteralPath $NewPath -Algorithm SHA256).Hash
    Copy-Item -LiteralPath $NewPath -Destination $StagePath -Force
    if ((Get-FileHash -LiteralPath $StagePath -Algorithm SHA256).Hash -ne $ExpectedHash) {{
        throw "staged update checksum mismatch"
    }}
    try {{
        if (Test-Path -LiteralPath $BackupPath) {{
            Remove-Item -LiteralPath $BackupPath -Force -ErrorAction SilentlyContinue
        }}
    }} catch {{
        Write-UpdateLog "remove old backup failed: $($_.Exception.Message)"
    }}
    # The one-file bootloader may hold the EXE after its Python child exits.
    $Moved = $false
    for ($attempt = 0; $attempt -lt 120; $attempt++) {{
        try {{
            Move-Item -LiteralPath $OldPath -Destination $BackupPath -Force
            $Moved = $true
            break
        }} catch {{
            Start-Sleep -Milliseconds 250
        }}
    }}
    if (!$Moved) {{ throw "old executable is still locked or not writable: $OldPath" }}
    Move-Item -LiteralPath $StagePath -Destination $OldPath -Force
    Try-UnblockFile $OldPath
    Write-UpdateLog "replacement complete"
    Start-UpdatedExecutable $OldPath $TargetDir
}} catch {{
    $message = $_.Exception.Message
    Write-UpdateLog ("apply update failed: " + $message)
    try {{
        if (!(Test-Path -LiteralPath $OldPath) -and (Test-Path -LiteralPath $BackupPath)) {{
            Move-Item -LiteralPath $BackupPath -Destination $OldPath -Force
            Write-UpdateLog "restored old executable from backup"
        }}
    }} catch {{
        Write-UpdateLog "restore old executable failed: $($_.Exception.Message)"
    }}
    $FailureMessage = "{failure}"
    if ($DownloadPage) {{
        $FailureMessage += "`n`n{address}$DownloadPage`n`n{opens}"
    }}
    Show-UpdateMessage $FailureMessage "{title}" "Warning"
    if ($DownloadPage) {{
        try {{
            Start-Process -FilePath $DownloadPage
        }} catch {{
            Write-UpdateLog "open download page failed: $($_.Exception.Message)"
        }}
    }}
    exit 1
}} finally {{
    if (Test-Path -LiteralPath $StagePath) {{
        Remove-Item -LiteralPath $StagePath -Force -ErrorAction SilentlyContinue
    }}
}}
"""


def _ps_single_quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _powershell_executable() -> str:
    system_root = os.environ.get("SystemRoot")
    if system_root:
        candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.exists():
            return str(candidate)
    return "powershell.exe"


def _windows_detached_flags() -> int:
    if os.name != "nt":
        return 0
    flags = 0
    flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
    flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return flags


def _windows_update_script_flags() -> int:
    if os.name != "nt":
        return 0
    # DETACHED_PROCESS overrides CREATE_NO_WINDOW and prevents PowerShell from
    # executing scripts on some Windows installations, even with exit code 0.
    return (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def _windows_update_script_environment() -> dict[str, str]:
    # Windows PowerShell must discover its own modules even if the app was
    # launched from PowerShell 7, whose inherited modules are incompatible.
    environment = {key: value for key, value in os.environ.items()
                   if key.upper() != "PSMODULEPATH"}
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return environment
