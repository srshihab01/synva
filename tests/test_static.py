import ast
import importlib
import pathlib
import py_compile
import re
import sys

from tests.helpers import AsyncCase

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = sorted(f for f in ROOT.rglob("*.py") if "tests" not in f.parts and "__pycache__" not in f.parts)
TOP = {"core", "features", "router", "security", "web"}


def module_name(path: pathlib.Path) -> str:
    rel = path.relative_to(ROOT).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


class StaticChecks(AsyncCase):
    def test_every_file_compiles(self):
        for f in SRC + sorted((ROOT / "tests").glob("*.py")):
            py_compile.compile(str(f), doraise=True)

    def test_every_module_imports(self):
        failures = []
        for f in SRC:
            name = module_name(f)
            if name == "main":
                continue
            try:
                importlib.import_module(name)
            except Exception as exc:
                failures.append((name, repr(exc)[:150]))
        self.assertEqual(failures, [])

    def test_no_circular_imports(self):
        """Module-level (import-time) project imports must form a DAG."""
        graph: dict[str, set[str]] = {}
        for f in SRC:
            name = module_name(f)
            deps = set()
            tree = ast.parse(f.read_text(encoding="utf-8"))
            for node in tree.body:                       # top-level only: lazy in-function imports are fine
                if isinstance(node, ast.Import):
                    deps.update(a.name for a in node.names if a.name.split(".")[0] in TOP)
                elif isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in TOP:
                    deps.add(node.module)
                    for a in node.names:
                        if f"{node.module}.{a.name}" in {module_name(x) for x in SRC}:
                            deps.add(f"{node.module}.{a.name}")
            deps.discard(name)           # a package __init__ importing its own submodules is not a cycle
            graph[name] = deps
        known = set(graph)
        state: dict[str, int] = {}
        stack: list[str] = []

        def visit(n):
            state[n] = 1
            stack.append(n)
            for d in graph.get(n, ()):
                if d not in known:
                    continue
                if state.get(d) == 1:
                    raise AssertionError("circular import: " + " -> ".join(stack[stack.index(d):] + [d]))
                if state.get(d) is None:
                    visit(d)
            stack.pop()
            state[n] = 2

        for n in sorted(known):
            if state.get(n) is None:
                visit(n)

    def test_requirements_parse_and_cover_third_party_imports(self):
        reqs = (ROOT / "requirements.txt").read_text().splitlines()
        names = {re.split(r"[<>=\[;\s]", r.strip(), 1)[0].lower().replace("_", "-") for r in reqs if r.strip() and not r.startswith("#")}
        for needed in ("aiohttp", "edge-tts", "gtts", "pillow", "pypdf", "fpdf2", "google-auth", "kurigram", "tzdata"):
            self.assertIn(needed, names)
        stdlib = set(sys.stdlib_module_names)
        import_to_dist = {"PIL": "pillow", "fpdf": "fpdf2", "gtts": "gtts", "edge_tts": "edge-tts", "google": "google-auth", "yt_dlp": "yt-dlp",
                          "pyrogram": "kurigram", "imageio_ffmpeg": "imageio-ffmpeg", "pypdfium2": "pypdfium2", "uharfbuzz": "uharfbuzz", "qrcode": "qrcode", "aiohttp": "aiohttp", "pypdf": "pypdf"}
        used = set()
        for f in SRC:
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    used.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    used.add(node.module.split(".")[0])
        third = {u for u in used if u not in stdlib and u not in TOP and u != "main"}
        missing = sorted(u for u in third if import_to_dist.get(u, u).lower().replace("_", "-") not in names)
        self.assertEqual(missing, [], f"imported but not in requirements.txt: {missing}")

    def test_env_example_documents_every_config_variable(self):
        cfg = (ROOT / "core" / "config.py").read_text()
        used = set(re.findall(r'(?:os\.environ\.get|_int_env|_bool_env)\(\s*"([A-Z0-9_]+)"', cfg))
        example = (ROOT / ".env.example").read_text()
        documented = set(re.findall(r"^([A-Z0-9_]+)=", example, re.M))
        self.assertEqual(sorted(used - documented), [], "env vars missing from .env.example")
        for must in ("API_ID", "API_HASH", "TELEGRAM_SESSION_STRING", "BOT_TOKEN", "FIREBASE_DB_URL", "FIREBASE_SERVICE_ACCOUNT_JSON", "DEFAULT_TIMEZONE", "ADMIN_ID", "QUIET_START_DEFAULT", "SCHEDULER_ENABLED"):
            self.assertIn(must, documented)

    def test_env_example_defaults_parse(self):
        """Loading the example verbatim (blank secrets) must not crash config parsing."""
        import os
        import subprocess
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(ROOT)}
        for line in (ROOT / ".env.example").read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, _, v = line.partition("=")
                env[k] = v
        out = subprocess.run([sys.executable, "-c", "import tests._stubs, core.config as c; print(c.PORT, c.AI_DAILY_LIMIT, c.SCHEMA_VERSION)"],
                             cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr[-400:])

    def test_no_secrets_committed(self):
        patterns = [r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b", r"AIza[0-9A-Za-z_-]{35}", r"gsk_[A-Za-z0-9]{30,}", r"-----BEGIN [A-Z ]*PRIVATE KEY-----\s*[A-Za-z0-9+/]{20,}",
                    r"\b[0-9a-f]{32}\b(?=.*API_HASH)"]
        for f in list(ROOT.rglob("*")):
            if not f.is_file() or f.suffix in (".png", ".jpg", ".zip", ".pyc") or ".git" in f.parts:
                continue
            if f.name == "test_security.py" or f.name == "test_static.py":
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
            for pat in patterns:
                self.assertIsNone(re.search(pat, text), f"possible secret in {f.relative_to(ROOT)}")
        self.assertFalse(list(ROOT.rglob("*.session")))
        self.assertFalse((ROOT / ".env").exists())

    def test_gitignore_protects_sessions_and_env(self):
        gi = (ROOT / ".gitignore").read_text()
        for needle in (".env", "*.session"):
            self.assertIn(needle, gi)

    def test_pyrogram_session_is_in_memory_only(self):
        src = (ROOT / "features/inspector/pyro_service.py").read_text()
        self.assertIn("in_memory=True", src)
        self.assertNotIn("workdir", src)

    def test_no_bare_untracked_create_task_on_request_paths(self):
        offenders = []
        for f in SRC:
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if re.match(r"^\s*asyncio\.create_task\(", line):
                    offenders.append(f"{f.relative_to(ROOT)}:{i}")
        self.assertEqual(offenders, [], "use core.tasks.spawn (keeps a strong reference)")

    def test_schema_version_matches_migrations(self):
        from core import config, migrations
        self.assertEqual(config.SCHEMA_VERSION, max(migrations._STEPS))

    def test_all_commands_in_help_are_registered_in_dispatcher(self):
        disp = (ROOT / "router/dispatcher.py").read_text()
        for cmd in ("/girlfriend", "/boyfriend", "/assistant", "/release", "/companion", "/id", "/checkin"):
            self.assertIn(f'"{cmd}"', disp + (ROOT / "features/ai/chat.py").read_text(), cmd)
