"""A Mac with Apple silicon that ssh reaches, for black-box tests of tools/helper/mac.sh: a HOME and
macOS's programs, on its charger until `battery` exists, lid open until `lid` exists, `caffeinate` logging pid and args, `sleep 60` waiting for `wake`.
"""
import shutil, sys
from .akmachine import SSH

# macOS `tail` rejects `--pid`; macOS `tar -c` adds `._` metadata unless COPYFILE_DISABLE=1;
# macOS `mv` takes only -f, -h, -i, -n, -v (no GNU -t or -T).
TAIL = ('#!/bin/sh\nfor a; do case $a in --) break ;; -[Ffqr]|-[bcn]*|[!-]*) ;; *) exit 64 ;;'
        f' esac; done\nexec {shutil.which("tail")} "$@"\n')
TAR = ('#!/bin/sh\ncase $1 in -c*) [ -n "${container:-}" ] || [ "${COPYFILE_DISABLE:-}" = 1 ]'
       f' || exit 64 ;; esac\nexec {shutil.which("tar")} "$@"\n')
MV = ('#!/bin/sh\nfor a; do case $a in --) break ;; -?*) case ${a#-} in *[!fhinv]*) exit 64 ;;'
      f' esac ;; *) break ;; esac; done\nPOSIXLY_CORRECT=1 exec {shutil.which("mv")} "$@"\n')
# Fake `container`: images, holding their build args, and running VMs are files; `run` executes
# in bwrap (`container=apple-container`); `exec` runs only an absolute path, with no PATH and a
# UTF-8 locale, against the /proc a test makes at roots/NAME/proc.
CONTAINER = r"""
import json, os, re, shutil, subprocess, sys
from pathlib import Path
state = Path(__file__).resolve().parent.parent / "container"
images, vms, words = state / "images", state / "vms", sys.argv[1:]
if words[:2] == ["image", "inspect"]: sys.exit(not (images / words[2]).exists())
elif words[0] == "list":
    out = []
    for p in vms.iterdir():
        try: out.append({"configuration": {"id": p.name, "resources": {"memoryInBytes": int(
            p.read_text()) << 20}}, "status": {"state": "running"}})
        except (FileNotFoundError, ValueError): pass
    print(json.dumps(out))
elif words[0] == "exec":
    if len(words) < 3 or not (vms / words[1]).exists() or not words[2].startswith("/"): sys.exit(1)
    proc = state / "roots" / words[1] / "proc"
    sys.exit(subprocess.run([shutil.which("bwrap"), "--dev-bind", "/", "/", "--bind", proc, "/proc",
                             "--", *words[2:]],
                            env={"PATH": "/nonexistent", "LC_ALL": "C.UTF-8"}).returncode)
elif words[0] == "build": (images / words[words.index("-t") + 1]).write_text(json.dumps(dict(
    words[i + 1].split("=", 1) for i, w in enumerate(words) if w == "--build-arg")))
elif words[0] == "run":
    flags, links, it = {}, {}, iter(words[1:])
    for w in it:
        if not w.startswith("--"): image = w; break
        if w == "--volume": out, inn = next(it).split(":")[:2]; links[inn] = out
        else: flags[w] = w in ("--rm", "--init", "--no-dns") or next(it)
    _, script, *args = it
    if not (images / image).exists(): sys.exit(1)
    with open(state / "runs.jsonl", "a") as log:
        log.write(json.dumps({"flags": flags, "links": links, "image": image}) + "\n")
    root = state / "roots" / flags["--name"]; shutil.rmtree(root, ignore_errors=True)
    for d in ("home/ak", "tmp", "sys/fs/cgroup"): (root / d).mkdir(parents=True)
    # A kill elsewhere on the host must not send this VM's piece back home.
    (root / "sys/fs/cgroup/memory.events").write_text("oom_kill 0\n")
    binds = []
    for inn, out in sorted(links.items()):
        if inn[1:] in ("in", "out", "mirror", "harness"): (root / inn[1:]).symlink_to(out)
        else: binds += ["--bind", out, inn]
    text = re.sub(r"(?<![\w.-])/(in|out|mirror|harness|home/ak|sys/fs/cgroup)\b", f"{root}/\\1",
                  (root / script[1:]).read_text())
    mem = root / "mem"; mem.write_text(flags["--memory"][:-1]); mem.replace(vms / flags["--name"])
    try:
        sys.exit(subprocess.run(["bwrap", "--dev-bind", "/", "/", *binds, "--", "bash", "-c", text,
                                 script, *args], env={
            "PATH": os.environ["PATH"], "HOME": f"{root}/home/ak", "TMPDIR": f"{root}/tmp",
            "container": "apple-container"}).returncode)
    finally: (vms / flags["--name"]).unlink(missing_ok=True)
"""


def install(home):
    """Make `home`'s ssh reach a Mac of its own; its directory."""
    mac = home.root / "mac"
    for d in ("home", "bin", "container/images", "container/vms"): (mac / d).mkdir(parents=True)
    for name, text in {
            "uname": '#!/bin/sh\n[ "$1" = -m ] && echo arm64 || echo Darwin\n',
            "hostname": '#!/bin/sh\necho acme-mac\n',
            "pmset": f'#!/bin/sh\n[ -e {mac}/battery ] || echo "\'AC Power\'"\n',
            "ioreg": f'#!/bin/sh\n[ -e "{mac}/lid" ] && s=Yes || s=No; echo "  \\"AppleClamshellState\\" = $s"\n',
            "sysctl": '#!/bin/sh\ncase $2 in hw.ncpu) echo 8 ;; hw.memsize) echo 34359738368 ;;'
                      ' vm.loadavg) echo "{ 0.5 0.5 0.5 }" ;; esac\n',
            "memory_pressure": '#!/bin/sh\necho "System-wide memory free percentage: 50%"\n',
            "caffeinate": f'#!/bin/sh\nprintf "%s\\n" "$$ $*" >>{mac}/caffeinate\n'
                          'while [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n',
            "sleep": f'#!/bin/sh\n[ "$1" != 60 ] && exec {shutil.which("sleep")} "$@"\n'
                     f'while [ -d "{mac}" ] && [ ! -e "{mac}/wake" ]; do {shutil.which("sleep")} 0.05; done\n',
            "lockf": '#!/bin/sh\n[ "$1" != -k ] || shift\n'
                     '[ "$1 $2" != "-t 0" ] || { shift 2; set -- -n "$@"; }\nexec flock "$@"\n',
            "curl": "#!/bin/sh\nexit 7\n", "mv": MV,
            "tail": TAIL, "tar": TAR, "container": f"#!{sys.executable}\n{CONTAINER}"}.items():
        path = mac / "bin" / name; path.write_text(text); path.chmod(0o755)
    home.fake("ssh", SSH.format(home=mac / "home", bin=mac / "bin"))
    return mac
