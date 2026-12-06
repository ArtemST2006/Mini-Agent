from pathlib import Path

from mini_agent.agent.tools.filesystem import WorkspaceFiles, is_link, workspace_path


class InstructionLoader:
    def load_for(self, workspace: Path, target: Path) -> str:
        files = WorkspaceFiles(workspace)
        path = workspace_path(files.root, target)
        directory = path if path.is_dir() else path.parent
        scopes = [directory]
        while scopes[-1] != files.root:
            scopes.append(scopes[-1].parent)

        instructions = []
        for scope in reversed(scopes):
            guide = scope / "AGENTS.md"
            if guide.is_file() and not is_link(guide):
                text = files.read_text(guide).strip()
                name = guide.relative_to(files.root).as_posix()
                instructions.append(f"[Инструкции {name}]\n{text}")
        return "\n\n".join(instructions)
