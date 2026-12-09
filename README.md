# AI Development Template

A minimal starting point for personal software projects built with an AI coding agent. It does not pick a stack.

## Defaults
- Host: Kubuntu Linux
- Target: Windows 10/11 x64
- IDE: Antigravity; coding agent: Claude Code
- Stack: chosen per project
- Database: PostgreSQL preferred, not required
- Windows build: hybrid. Build on Linux when the stack can reliably target Windows; otherwise build and test on a Windows machine. A cross-compiled build still needs to be tested on Windows.

## Start a project
1. Copy this template (or use it as a GitHub template).
2. Fill in `docs/PROJECT_BRIEF.md`, including the build/test/run commands once the stack is chosen.
3. Work with the agent; it follows `AGENTS.md`.

## Files
- `AGENTS.md`: rules for AI agents
- `CLAUDE.md`: Claude Code entry point (points to `AGENTS.md`)
- `docs/PROJECT_BRIEF.md`: project description and commands
- `.gitignore`: build outputs, caches and secrets
- `.gitattributes`: line endings (LF, CRLF for Windows scripts)

Add CI, build scripts, Docker or extra docs only when a project actually needs them. Never commit secrets, `.env` files, signing keys or production data.
