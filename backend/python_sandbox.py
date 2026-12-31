"""Disposable case runner for local Docker Desktop or an isolated Linux worker."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

IMAGE = "python@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2"
LANGUAGES = {"java", "c", "cpp", "cc", "cxx", "go", "js", "mjs", "ts", "py"}
RUNNER = "sha256:9fb21bf6bf0af60331ba61114ba9697c5e1510c059557e0e14d0c7068e73530c"
# Linux Docker loads the amd64 config digest, not the Desktop OCI index.
GUEST_RUNNER = "sha256:492d18d993d42c690eeeca5e4047c237298883853011094b4bebfd22af55e18d"
LIMIT = 32768
# Trusted PID 1. No user input appears in Docker configuration or command arguments.
BOOT = r"""
import os, json, sys, subprocess, resource, signal
from pathlib import Path
def require(ok):
    if not ok:
        sys.exit(90)
status = Path('/proc/self/status').read_text().splitlines()
require(os.getuid()==65534 and os.getgid()==65534)
require('Seccomp:\t2' in status and 'NoNewPrivs:\t1' in status)
require('CapEff:\t0000000000000000' in status)
require(os.statvfs('/').f_flag & os.ST_RDONLY)
guest = sys.argv[2] == 'vm'
if guest:
    import socket, fcntl, struct
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
        for _, iface in socket.if_nameindex():
            if iface != 'lo':
                flags=fcntl.ioctl(sock,0x8913,struct.pack('256s',iface.encode()))
                require(not (struct.unpack_from('H',flags,16)[0] & 1))
    require(len(Path('/proc/net/route').read_text().splitlines()) == 1)
    require(all(line.split()[-1]=='lo' for line in Path('/proc/net/ipv6_route').read_text().splitlines()))
else:
    require(set(os.listdir('/sys/class/net')) == {'lo'})
cg = Path('/sys/fs/cgroup')
extended = sys.argv[1] != 'py'
require(int((cg/'memory.max').read_text()) <= (402653184 if extended else 134217728))
if guest:
    require(len(Path('/proc/swaps').read_text().splitlines())==1)
    require(any(line.split()[:2]==['SwapTotal:', '0'] for line in Path('/proc/meminfo').read_text().splitlines()))
else:
    require(int((cg/'memory.swap.max').read_text()) == 0)
require(int((cg/'pids.max').read_text()) <= (48 if extended else 16))
quota, period = map(int,(cg/'cpu.max').read_text().split())
require(quota <= period)
require(resource.getrlimit(resource.RLIMIT_CPU)[1] == (12 if extended else 2))
require(not os.path.exists('/var/run/docker.sock'))
payload=json.load(sys.stdin)
if not extended and payload.get('automated'):
    import ast, io, tokenize
    try:
        encoding,_ = tokenize.detect_encoding(io.BytesIO(payload['source'].encode()).readline)
        if encoding not in ('utf-8', 'utf-8-sig'):
            sys.exit(94)
        tree = ast.parse(payload['source'])
    except (ValueError, SyntaxError, RecursionError):
        sys.exit(94)
    blocked = {'open','exec','eval','compile','globals','locals','vars','dir','getattr',
               'setattr','delattr','breakpoint','help','memoryview','inputhook','exit','quit'}
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom,ast.ClassDef)):
            sys.exit(94)
        if isinstance(node,(ast.Name,ast.Attribute)):
            name = node.id if isinstance(node,ast.Name) else node.attr
            if name.startswith('__') or name in blocked:
                sys.exit(94)
lang=sys.argv[1]
os.chdir('/tmp')
env={'LANG':'C.UTF-8'}
src='Main.java' if lang=='java' else 'main.'+lang
Path(src).write_text(payload['source'],encoding='utf-8')
command=[sys.executable,'-I','-B','-S','-X','utf8','/tmp/main.py']
if extended:
    env.update(PATH='/usr/bin:/bin',HOME='/tmp',GOCACHE='/tmp/cache',
               GO111MODULE='off',GOPROXY='off',CGO_ENABLED='0',GOMAXPROCS='1')
    vm=['-XX:ActiveProcessorCount=1','-XX:+UseSerialGC','-Xmx96m']
    command=['/work/main']
    if lang=='java':
        build=['javac',*['-J'+x for x in vm],'-proc:none',src]
        command=['java',*vm,'-cp','/tmp','Main']
    elif lang in ('js','mjs','ts'):
        command=['node','--max-old-space-size=64','main.js' if lang=='ts' else src]
        build=['node','--check',src]
        if lang=='ts':
            Path('io.d.ts').write_text('declare var require: any; declare var process: any;')
            build=['tsc','--target','es2020','--module','commonjs','--skipLibCheck',
                   '--noEmitOnError','io.d.ts',src]
    elif lang=='go':
        build=['go','build','-o','/work/main',src]
    else:
        build=['gcc' if lang=='c' else 'g++','-std=c17' if lang=='c' else '-std=c++17',
               src,'-o','/work/main','-lm']
    try:
        result=subprocess.run(build,env=env,stdin=subprocess.DEVNULL,
                              stdout=sys.stderr,timeout=14)
    except subprocess.TimeoutExpired:
        sys.exit(91)
    if result.returncode:
        sys.exit(95)
def limits():
    resource.setrlimit(resource.RLIMIT_CPU,(2,2))
child=subprocess.Popen(command,stdin=subprocess.PIPE,env=env,preexec_fn=limits,
                       start_new_session=True)
try:
    child.communicate(payload['input'].encode(),timeout=4)
except subprocess.TimeoutExpired:
    child.kill()
    sys.exit(91)
sys.exit(0 if child.returncode==0 else 92 if child.returncode==-signal.SIGKILL else 93)
"""


def run_case(
    source: str,
    stdin: str,
    expected: str,
    *,
    automated: bool = False,
    language: str = "py",
    isolated: bool = False,
    modal_guest: bool = False,
) -> dict:
    if language not in LANGUAGES:
        raise ValueError("Unsupported language")
    extended = language != "py"
    image = os.getenv("PROOFTEST_RUNNER_IMAGE", RUNNER) if extended else IMAGE
    if modal_guest:
        if isolated or os.name != "posix" or not os.path.isfile("/opt/prooftest/runner.tar.gz"):
            raise RuntimeError("Expected Modal guest")
        image = GUEST_RUNNER
    if extended and not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise RuntimeError("Pinned image required")
    docker = shutil.which("docker")
    if not docker or (os.name != "nt" and not isolated and not modal_guest):
        raise RuntimeError("Local Docker Desktop required")
    if isolated:
        if os.name != "posix" or os.getuid() == 0:
            raise RuntimeError("Dedicated non-root worker required")
        if extended and not os.environ.get("PROOFTEST_RUNNER_IMAGE"):
            raise RuntimeError("Worker image must be pinned explicitly")
    config = tempfile.TemporaryDirectory()
    host = (
        "unix:///var/run/docker.sock"
        if isolated or modal_guest
        else "npipe:////./pipe/dockerDesktopLinuxEngine"
    )
    cli = [docker, "--config", config.name, "--host", host]
    env = {
        k: os.environ[k]
        for k in ("SystemRoot", "PATH", "USERPROFILE", "TEMP", "TMP")
        if k in os.environ
    }
    name = "pt-case-" + uuid4().hex
    options = [
        "--name",
        name,
        "--interactive",
        "--pull=never",
        "--network=none",
        "--read-only",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777"
        if extended
        else "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=4m,mode=1777",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=384m" if extended else "--memory=128m",
        "--memory-swap=384m" if extended else "--memory-swap=128m",
        "--pids-limit=48" if extended else "--pids-limit=16",
        "--cpus=1",
        "--ulimit=cpu=12:12" if extended else "--ulimit=cpu=2:2",
        "--ulimit=nofile=128:128" if extended else "--ulimit=nofile=32:32",
        "--ulimit=core=0:0",
        "--ulimit=fsize=16777216:16777216" if extended else "--ulimit=fsize=1048576:1048576",
        "--shm-size=4m",
        "--ipc=private",
        "--cgroupns=private",
        "--log-driver=none",
        "--restart=no",
        "--entrypoint=/usr/local/bin/python",
        image,
        "-I",
        "-B",
        "-S",
        "-c",
        BOOT,
        language,
        "vm" if modal_guest else "default",
    ]
    if extended:
        if language in {"c", "cpp", "cc", "cxx", "go"}:
            options.insert(0, "--tmpfs=/work:rw,exec,nosuid,nodev,size=32m,mode=1777")
    if isolated:
        options.insert(0, "--runtime=io.containerd.kata.v2")
    data = json.dumps(
        {"source": source, "input": stdin, "automated": automated}, ensure_ascii=False
    ).encode()
    output = bytearray()
    errors = bytearray()
    overflow = threading.Event()
    failed = threading.Event()
    lock = threading.Lock()

    def read(pipe, buf):
        try:
            with pipe:
                while chunk := pipe.read1(4096):
                    with lock:
                        if len(output) + len(errors) + len(chunk) > LIMIT:
                            overflow.set()
                            return
                        buf.extend(chunk)
        except OSError:
            failed.set()

    def feed(pipe):
        try:
            with pipe:
                pipe.write(data)
        except OSError:
            failed.set()

    proc = None
    try:
        if isolated:
            existing = subprocess.check_output(
                [*cli, "ps", "-aq", "--filter", "name=^/pt-case-"],
                timeout=4,
                env=env,
                stderr=subprocess.DEVNULL,
            )
            if existing.strip():
                raise RuntimeError("Worker cleanup required")
        subprocess.run(
            [*cli, "create", *options],
            env=env,
            timeout=10,
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if isolated:
            configured = subprocess.check_output(
                [*cli, "inspect", "--format", "{{.HostConfig.Runtime}}", name],
                timeout=4,
                env=env,
                stderr=subprocess.DEVNULL,
            )
            if configured.strip() != b"io.containerd.kata.v2":
                raise RuntimeError("VM runtime required")
        proc = subprocess.Popen(
            [*cli, "start", "-ai", name],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        threads = [
            threading.Thread(target=fn, args=args, daemon=True)
            for fn, args in [
                (read, (proc.stdout, output)),
                (read, (proc.stderr, errors)),
                (feed, (proc.stdin,)),
            ]
        ]
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + (23 if extended else 9)
        while proc.poll() is None:
            if overflow.wait(0.04):
                return {"status": "output_limit"}
            if time.monotonic() > deadline:
                return {"status": "timeout"}
        for thread in threads:
            thread.join(timeout=1)
        if overflow.is_set():
            return {"status": "output_limit"}
        if failed.is_set() or any(t.is_alive() for t in threads):
            raise RuntimeError("I/O failed")
        if proc.returncode in (91, 92, 137):
            return {"status": "timeout" if proc.returncode == 91 else "resource_limit"}
        if proc.returncode == 95:
            return {"status": "compile_error"}
        if proc.returncode == 94:
            return {"status": "blocked"}
        if proc.returncode == 93:
            return {"status": "runtime_error"}
        if proc.returncode != 0:
            raise RuntimeError("Isolation or startup failed")
        try:
            actual = output.decode("utf8").replace("\r\n", "\n")
        except UnicodeError:
            return {"status": "invalid_output"}
        match = actual.removesuffix("\n") == expected.replace("\r\n", "\n").removesuffix("\n")
        return {"status": "passed" if match else "mismatch", "stdout": actual}
    finally:
        try:
            subprocess.run(
                [*cli, "rm", "-f", "-v", name],
                env=env,
                timeout=8,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        finally:
            if proc and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
            config.cleanup()
