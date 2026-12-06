import asyncio
import base64
import csv
import io
import os
from contextlib import suppress
from pathlib import Path
from typing import Literal
from uuid import uuid4

from mini_agent.contracts import CommandResult

DEFAULT_POWERSHELL_IMAGE = "mcr.microsoft.com/powershell:7.4-ubuntu-22.04"

class DockerSandbox:
    def __init__(
        self,
        workspace: Path,
        *,
        linux_image: str = "ubuntu:24.04",
        windows_image: str = "",
        linux_powershell_image: str = DEFAULT_POWERSHELL_IMAGE,
        timeout: float = 30,
        max_output: int = 16_000,
    ) -> None:
        self.workspace = workspace.resolve(strict=True)
        self.linux_image = linux_image
        self.windows_image = windows_image
        self.linux_powershell_image = linux_powershell_image
        self.timeout = timeout
        self.max_output = max_output

    async def run(self, command: str, shell: Literal["bash", "pwsh"] = "bash") -> CommandResult:
        name = f"mini-agent-{uuid4().hex}"
        args = self._create_args(name, command, shell)
        try:
            # Сначала дождаться создания, затем запустить код с его собственным тайм-аутом.
            # При остановке docker start контейнер с известным именем уже можно удалить.
            setup_timeout = max(30, self.timeout)
            created = await self._execute(args, setup_timeout, "подготовки контейнера")
            if created.exit_code != 0:
                return created
            return await self._execute(
                ["docker", "start", "--attach", name], self.timeout, "команды"
            )
        finally:
            await self._remove(name)

    async def _execute(self, args: list[str], timeout: float, stage: str) -> CommandResult:
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
        except FileNotFoundError:
            raise RuntimeError("Для выполнения команд в песочнице нужен Docker CLI") from None

        streams = asyncio.gather(
            self._read_output(process.stdout), self._read_output(process.stderr), process.wait()
        )
        try:
            stdout, stderr, status = await asyncio.wait_for(
                asyncio.shield(streams), timeout=timeout
            )
        except (TimeoutError, asyncio.CancelledError) as error:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
            with suppress(TimeoutError):
                await asyncio.wait_for(streams, timeout=5)
            if isinstance(error, asyncio.CancelledError):
                raise
            return CommandResult(124, "", f"Превышен тайм-аут {stage} ({timeout:g} с)")
        return CommandResult(status, stdout, stderr)

    def _create_args(self, name: str, command: str, shell: Literal["bash", "pwsh"]) -> list[str]:
        windows = shell == "pwsh" and bool(self.windows_image)
        if shell == "bash":
            image = self.linux_image
            shell_args = ["--noprofile", "--norc", "-c", command]
        elif shell == "pwsh":
            image = self.windows_image if windows else self.linux_powershell_image
            script = (
                "if ($PSVersionTable.PSVersion.Major -lt 7) { exit 1 }\n"
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)\n"
                "$OutputEncoding = [Console]::OutputEncoding\n" + command
            )
            encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
            shell_args = ["-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        else:
            raise ValueError("Поддерживаются оболочки bash и pwsh")
        if not image or image.startswith("-"):
            raise ValueError(f"Настройте Docker-образ для {shell} в разделе sandbox")

        destination = r"C:\workspace" if windows else "/workspace"
        mount = io.StringIO()
        csv.writer(mount, lineterminator="\n").writerow(
            ["type=bind", f"source={self.workspace}", f"target={destination}", "readonly"]
        )
        args = ["docker", "create", "--rm", "--name", name, "--pull=never", "--memory=512m"]
        if windows:
            args.append("--isolation=hyperv")
        else:
            uid = getattr(os, "getuid", lambda: 65534)() or 65534
            gid = getattr(os, "getgid", lambda: 65534)() or 65534
            args.extend(
                [
                    "--network=none",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--cpus=1",
                    "--pids-limit=64",
                    "--read-only",
                    "--tmpfs=/tmp:rw,nosuid,nodev,size=64m",
                    "--env",
                    "HOME=/tmp",
                    "--user",
                    f"{uid}:{gid}",
                ]
            )
        # Docker может автоматически передавать прокси из конфигурации клиента.
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY"):
            args.extend(["--env", f"{key}=", "--env", f"{key.lower()}="])
        if shell == "pwsh":
            args.extend(["--env", "POWERSHELL_TELEMETRY_OPTOUT=1"])
        return args + [
            "--mount",
            mount.getvalue().removesuffix("\n"),
            "--workdir",
            destination,
            "--entrypoint",
            shell,
            image,
            *shell_args,
        ]

    async def _read_output(self, stream: asyncio.StreamReader) -> str:
        output = bytearray()
        truncated = False
        while chunk := await stream.read(4096):
            room = self.max_output - len(output)
            truncated = truncated or len(chunk) > room
            output.extend(chunk[:room])
        text = output.decode("utf-8", errors="replace")
        return text + ("\n[вывод усечён]" if truncated else "")

    @staticmethod
    async def _remove(name: str) -> None:
        with suppress(OSError):
            cleanup = await asyncio.create_subprocess_exec(
                "docker",
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(cleanup.wait(), timeout=5)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    cleanup.kill()
                await cleanup.wait()
