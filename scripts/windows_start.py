"""Windows launcher for the local app, a private demo, and separately deployed services."""
import argparse
import base64
from contextlib import contextmanager, nullcontext
import csv
import ctypes
from ctypes import wintypes
import hashlib
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
import webbrowser

from .init_demo import private_write

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / ".local"
DEFAULT_PROFILE = PRIVATE / "demo" / "profile.json"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HTTP = build_opener(ProxyHandler({}))
DATABASE = "store_system_demo"


def private_directory(path):
    if path.exists():
        return
    path.mkdir(parents=True, mode=0o700)
    if os.name == "nt":
        identity = subprocess.check_output(["whoami.exe", "/user", "/fo", "csv", "/nh"], text=True,
                                           creationflags=HIDDEN).strip()
        sid = next(csv.reader([identity]))[1]
        subprocess.run(["icacls.exe", str(path), "/inheritance:r", "/grant:r",
                        f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"], check=True, creationflags=HIDDEN,
                       stdout=subprocess.DEVNULL)


def port_number(value):
    port = int(value)
    if not 1024 <= port <= 65535:
        raise ValueError("Ports must be between 1024 and 65535.")
    return port


def require_free(port):
    with socket.socket() as probe:
        try:
            if os.name == "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            raise ValueError(f"Loopback port {port} is already in use or unavailable.") from exc


@contextmanager
def profile_lock(path):
    import msvcrt

    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ValueError(f"The demo profile is already in use: {path.parent}") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def control_name(args):
    if args.mode == "Local":
        identity = f"local:{args.port or 5000}"
    elif args.component == "Edge":
        identity = f"edge:{args.port or 5311}"
    elif args.component == "Central" and args.profile is None:
        identity = f"central:{args.port or 8310}"
    else:
        identity = str((args.profile or DEFAULT_PROFILE).resolve()).casefold()
    digest = hashlib.sha256(f"{str(ROOT).casefold()}:{identity}".encode("utf-8")).hexdigest()
    return rf"Local\StoreSystem-{digest}"


@contextmanager
def service_control(args):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    name = control_name(args)
    if args.stop:
        handle = kernel.OpenEventW(0x0002, False, name)  # EVENT_MODIFY_STATE
        if not handle and ctypes.get_last_error() == 2:
            print("These services are already stopped.")
            yield None
            return
    else:
        ctypes.set_last_error(0)
        handle = kernel.CreateEventW(None, True, False, name)
        if handle and ctypes.get_last_error() == 183:
            kernel.CloseHandle(handle)
            raise ValueError("These services already have a launcher. Use the same options with -Stop.")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if args.stop:
            if not kernel.SetEvent(handle):
                raise ctypes.WinError(ctypes.get_last_error())
            print("Stop requested.")
        yield lambda: kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


@dataclass
class DemoProfile:
    path: Path
    values: dict

    @property
    def directory(self):
        return self.path.parent

    @property
    def pg_bin(self):
        return Path(self.values["postgres_bin"])

    @property
    def pg_data(self):
        return Path(self.values["postgres_data"])

    @property
    def central_port(self):
        return self.values["central_port"]

    def ports(self):
        return [self.values[key] for key in ("pg_port", "central_port", "mk_port", "st_port")]

    def verify(self):
        ports = [port_number(value) for value in self.ports()]
        if len(set(ports)) != len(ports):
            raise ValueError("The PostgreSQL, central and two store ports must differ.")
        for directory in (self.pg_bin, self.pg_data):
            if not directory.is_absolute() or (os.name == "nt" and not str(directory).isascii()):
                raise ValueError("Use absolute ASCII paths for the native PostgreSQL bin and data directories.")
        for utility in ("initdb", "pg_ctl", "psql", "createdb"):
            if not (self.pg_bin / f"{utility}.exe").is_file():
                raise ValueError(f"PostgreSQL executable missing: {self.pg_bin / (utility + '.exe')}")

    def environment(self, *, admin=False):
        secrets_data = self.values["secrets"]
        address = f"127.0.0.1:{self.values['pg_port']}/{DATABASE}"
        env = os.environ.copy()
        for name in ("PGPASSWORD", "FT_MIGRATION_URL", "FT_DB_RUNTIME_PASSWORD", "FT_ENABLE_DEMO", "FT_TEST_DATABASE"):
            env.pop(name, None)
        env.update({
            "FT_DATABASE_URL": f"postgresql+psycopg://ft_api:{secrets_data['api']}@{address}",
            "FT_TEMPLATE_KEYS": json.dumps({"v1": secrets_data["template"]}),
            "FT_ACTIVE_TEMPLATE_KEY": "v1",
            "FT_INSECURE_LOCAL": "1",
            "FT_ALLOWED_HOSTS": "127.0.0.1,localhost",
            "FT_DEMO_CENTRAL_URL": f"http://127.0.0.1:{self.central_port}",
            "FT_DEMO_DIR": str(self.directory),
            "FT_LOCAL_AI_MODEL": os.getenv("FT_LOCAL_AI_MODEL", ""),
        })
        if admin:
            env.update({
                "PGPASSWORD": secrets_data["owner"],
                "FT_MIGRATION_URL": f"postgresql+psycopg://ft_owner:{secrets_data['owner']}@{address}",
                "FT_DB_RUNTIME_PASSWORD": secrets_data["api"],
            })
        return env

    @classmethod
    def read(cls, path):
        try:
            profile = cls(path, json.loads(path.read_text(encoding="utf-8-sig")))
        except FileNotFoundError as exc:
            raise ValueError(f"Demo profile missing: {path}. Use Start.ps1 with -InitializeDemo.") from exc
        profile.verify()
        return profile

    @classmethod
    def initialize(cls, path, args):
        if path.is_file():
            profile = cls.read(path)
            if (profile.pg_bin.resolve() != args.pg_bin.resolve() or profile.pg_data.resolve() != args.pg_data.resolve()
                    or profile.ports() != [args.pg_port, args.central_port, args.mk_port, args.st_port]):
                raise ValueError("Initialization options differ from the existing profile. Use a new profile for another demo.")
            return profile
        if args.pg_data.exists() and any(args.pg_data.iterdir()):
            raise ValueError("Choose an empty PostgreSQL directory for a new demo.")
        profile = cls(path, {
            "postgres_bin": str(args.pg_bin.resolve()),
            "postgres_data": str(args.pg_data.resolve()),
            "pg_port": args.pg_port,
            "central_port": args.central_port,
            "mk_port": args.mk_port,
            "st_port": args.st_port,
            "secrets": {
                "owner": secrets.token_urlsafe(32),
                "api": secrets.token_urlsafe(32),
                "template": base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
            },
        })
        profile.verify()
        for port in profile.ports():
            require_free(port)
        private_write(path, json.dumps(profile.values, indent=2) + "\n", exclusive=True)
        return profile

    def pg(self, utility, *arguments, **options):
        return subprocess.run([str(self.pg_bin / f"{utility}.exe"), *map(str, arguments)],
                              cwd=self.pg_data, env=self.environment(admin=True),
                              creationflags=HIDDEN, **options)

    @contextmanager
    def database(self, *, initialize=False):
        if not (self.pg_data / "PG_VERSION").is_file():
            if not initialize:
                raise ValueError("Demo PostgreSQL needs -InitializeDemo.")
            private_directory(self.pg_data)
            key_dir = self.pg_data.with_name(f".{self.pg_data.name}-init-{secrets.token_hex(6)}")
            private_directory(key_dir)
            key_file = key_dir / "init.key"
            private_write(key_file, self.values["secrets"]["owner"] + "\n", exclusive=True)
            try:
                self.pg("initdb", "-D", self.pg_data, "-U", "ft_owner", "-A", "scram-sha-256", "-E", "UTF8",
                        "--locale=C", "--pwfile=" + str(key_file), check=True)
            finally:
                key_file.unlink(missing_ok=True)
                key_dir.rmdir()
        ctl = ("-D", self.pg_data)
        if self.pg("pg_ctl", *ctl, "status", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            raise ValueError("The profile's PostgreSQL data directory already has a running server.")
        port = self.values["pg_port"]
        require_free(port)
        self.pg("pg_ctl", *ctl, "-l", self.pg_data / "launcher.log", "-o", f"-p {port} -h 127.0.0.1", "-w",
                "start", check=True)
        try:
            yield
        finally:
            self.pg("pg_ctl", *ctl, "-m", "fast", "-w", "stop", check=True)

    def install_schema(self, python):
        connect = ("-w", "-h", "127.0.0.1", "-p", self.values["pg_port"], "-U", "ft_owner")
        found = self.pg("psql", *connect, "-d", "postgres", "-Atqc",
                        f"SELECT 1 FROM pg_database WHERE datname='{DATABASE}'", capture_output=True, check=True)
        if not found.stdout.strip():
            self.pg("createdb", *connect, DATABASE, check=True)
        env = self.environment(admin=True)
        subprocess.run([str(python), "-B", "-m", "alembic", "-c", "central/alembic.ini", "upgrade", "head"],
                       cwd=ROOT, env=env, check=True)
        env["FT_ENABLE_DEMO"] = "1"
        subprocess.run([str(python), "-B", "-m", "scripts.seed_demo"], cwd=ROOT, env=env, check=True)


def service_spec(python, name, args, port=None, path=None, env=None):
    if not python.is_file():
        raise ValueError(f"Python executable missing: {python}")
    return (name, [str(python), "-B", *args], port, path, env)


def central_spec(python, port, env=None):
    return service_spec(python, "central", ["-m", "uvicorn", "central.app.main:create_app", "--factory",
                                            "--host", "127.0.0.1", "--port", str(port), "--no-access-log"],
                        port, "/readyz", env)


def edge_specs(python, code, config, port):
    if not config.is_file():
        raise ValueError(f"Device configuration missing: {config}")
    return [
        service_spec(python, f"store-{code}", ["-m", "edge.run", "--config", str(config), "--port", str(port)],
                     port, "/healthz"),
        service_spec(python, f"sync-{code}", ["-m", "edge.send_events", "--config", str(config)]),
    ]


def wait_ready(process, name, url, log, stop_requested):
    until = time.monotonic() + 100
    while time.monotonic() < until:
        if stop_requested():
            raise KeyboardInterrupt
        if process.poll() is not None:
            break
        if url is None:
            time.sleep(1)
            if process.poll() is None:
                return
            break
        try:
            with HTTP.open(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(.35)
    raise RuntimeError(f"{name} did not become ready. See {log}")


def serve(specs, *, stop_requested, browser=None):
    for _, _, port, _, _ in specs:
        if port is not None:
            require_free(port)
    logs = PRIVATE / "logs"
    logs.mkdir(exist_ok=True)
    children = []
    try:
        for name, command, port, path, env in specs:
            # A separate process group allows CTRL_BREAK without signaling other project services.
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            log = logs / f"{name}-{port or os.getpid()}.log"
            with log.open("ab") as output:
                process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=output,
                                           stderr=subprocess.STDOUT, creationflags=flags)
            children.append((name, process, log))
            address = f"http://127.0.0.1:{port}" if port is not None else None
            wait_ready(process, name, address + path if address else None, log, stop_requested)
            print(f"{name}: {address or 'running'}", flush=True)
        if browser:
            webbrowser.open(browser)
        print("Press Ctrl+C or run the same launcher with -Stop.", flush=True)
        while not stop_requested():
            for name, process, log in children:
                if process.poll() is not None:
                    raise RuntimeError(f"{name} stopped with status {process.returncode}. See {log}")
            time.sleep(.5)
    finally:
        for name, process, _ in reversed(children):
            if process.poll() is None:
                try:
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    process.terminate()
                    process.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("Local", "MultiStore"), required=True)
    parser.add_argument("--component", choices=("All", "Central", "Edge"), default="All")
    parser.add_argument("--vision-python", type=Path, required=True)
    parser.add_argument("--central-python", type=Path, required=True)
    parser.add_argument("--profile", type=Path)
    parser.add_argument("--device-config", type=Path)
    parser.add_argument("--port", type=port_number)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--stop", action="store_true")
    parser.add_argument("--initialize-demo", action="store_true")
    parser.add_argument("--pg-bin", type=Path)
    parser.add_argument("--pg-data", type=Path)
    for key, default in (("pg", 55481), ("central", 8310), ("mk", 5311), ("st", 5312)):
        parser.add_argument(f"--{key}-port", type=port_number, default=default)
    args = parser.parse_args()
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.default_int_handler)
    try:
        private_directory(PRIVATE)
        if args.stop and (args.check or args.initialize_demo):
            parser.error("--stop cannot be combined with --check or --initialize-demo.")
        control = nullcontext(lambda: False) if args.check or args.initialize_demo else service_control(args)
        with control as stopped:
            if not args.stop:
                return dispatch(args, stopped)
    except KeyboardInterrupt:
        return 0
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
    return 0


def dispatch(args, stop_requested):
    if args.mode == "Local":
        if args.initialize_demo or args.profile or args.device_config or args.component != "All":
            raise ValueError("Local mode uses the standalone data directory and -Port.")
        port = args.port or 5000
        command = ["-m", "standalone.run", "--port", str(port), "--no-browser"]
        if args.check:
            return subprocess.run([str(args.vision_python), "-B", *command, "--check"], cwd=ROOT).returncode
        serve([service_spec(args.vision_python, "local", command, port, "/health")],
              stop_requested=stop_requested, browser=None if args.no_browser else f"http://127.0.0.1:{port}/")
    elif args.component == "Edge":
        if not args.device_config or args.profile or args.initialize_demo:
            raise ValueError("Edge mode requires -DeviceConfig.")
        port = args.port or 5311
        specs = edge_specs(args.vision_python, str(port), args.device_config, port)
        if args.check:
            from edge.src.multistore.config import DeviceConfig
            DeviceConfig.read(args.device_config).headers()
            print(f"Device configuration is valid. Planned workbench port: {port}")
            return 0
        serve(specs, stop_requested=stop_requested, browser=None if args.no_browser else f"http://127.0.0.1:{port}/store/")
    elif args.component == "Central" and args.profile is None:
        if args.initialize_demo or args.device_config:
            raise ValueError("The standalone central component uses FT_DATABASE_URL and the template-key environment.")
        port = args.port or 8310
        if args.check:
            from central.app.db import check_runtime, engine_from_env
            from central.app.face_crypto import TemplateKeys
            engine = engine_from_env()
            try:
                check_runtime(engine)
                TemplateKeys.from_env()
            finally:
                engine.dispose()
            print(f"Central database and keys are ready. Planned central port: {port}")
            return 0
        env = {key: value for key, value in os.environ.items()
               if key not in {"FT_MIGRATION_URL", "FT_DB_RUNTIME_PASSWORD", "PGPASSWORD", "FT_TEST_DATABASE"}}
        serve([central_spec(args.central_python, port, env)],
              stop_requested=stop_requested, browser=None if args.no_browser else f"http://127.0.0.1:{port}/dashboard")
    else:
        if args.device_config or args.port:
            raise ValueError("Use the saved profile's ports for the demo. Use -Component Edge for a single configured store.")
        path = args.profile or DEFAULT_PROFILE
        if args.initialize_demo:
            if not args.pg_bin or not args.pg_data:
                raise ValueError("Provide -PostgresBin and -PostgresData to initialize the demo.")
            private_directory(path.parent)
        if not path.parent.is_dir():
            raise ValueError(f"Demo profile missing: {path}. Use Start.ps1 with -InitializeDemo.")
        with profile_lock(path.with_suffix(".lock")):
            profile = DemoProfile.initialize(path, args) if args.initialize_demo else DemoProfile.read(path)
            if args.initialize_demo:
                with profile.database(initialize=True):
                    profile.install_schema(args.central_python)
                print(f"Demo initialized. Configuration: {profile.path}")
                return 0
            specs = [central_spec(args.central_python, profile.central_port, profile.environment())]
            if args.component == "All":
                for code in ("mk", "st"):
                    specs.extend(edge_specs(args.vision_python, code, profile.directory / f"{code}-01.json",
                                            profile.values[f"{code}_port"]))
            if args.check:
                print("Demo profile is valid. Ports:", ", ".join(map(str, profile.ports())))
                return 0
            with profile.database():
                serve(specs, stop_requested=stop_requested, browser=None if args.no_browser else f"http://127.0.0.1:{profile.central_port}/dashboard")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
