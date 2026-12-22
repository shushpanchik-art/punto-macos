"""Opt-in macOS launchd experiment. --selftest is pure; default does nothing."""
import argparse, importlib, io, json, os, plistlib, re, shlex, shutil, signal
import subprocess as sp
import sys, tarfile, tempfile, time, uuid
from pathlib import Path

PIN = "779d6d125042490c619b194572cc8a61c6b54cbf"
CTL = "/bin/launchctl"
THROTTLE = 10
WINDOW = 2 * THROTTLE + 3
PREFIX = "org.openai.ap7-probe."
MARKER = Path(__file__).resolve()

def require(value, message):
    if not value:
        raise RuntimeError(message)

def cmd(*args):
    return sp.run(args, capture_output=True, text=True, timeout=28, check=False)

def event(path, kind, **kw):
    row = json.dumps(dict(kind=kind, pid=os.getpid(), ppid=os.getppid(),
                          tick=time.monotonic_ns(), **kw), sort_keys=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (row + "\n").encode())
    finally:
        os.close(fd)

def evidence(path):
    if not path.exists():
        return []
    return [json.loads(s) for s in path.read_text().splitlines()]

def select(rows, kind):
    return [x for x in rows if x["kind"] == kind]

def until(predicate, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.08)
    return None

def proc_identity(pid):
    r = cmd("/bin/ps", "-p", str(pid), "-o", "lstart=", "-o", "command=")
    if r.returncode == 1 and not r.stdout.strip():
        return None
    require(r.returncode == 0 and r.stdout.strip(), "identity unknown")
    return r.stdout.strip()

def classify(case, rows):
    starts = select(rows, "supervisor"); exits = select(rows, "exit")
    spawned = select(rows, "spawn"); reaped = select(rows, "reaped")
    child_seen = select(rows, "child")
    require(len({x["pid"] for x in starts}) == len(starts), "PID reuse or ambiguous start")
    require([e["tick"] for e in sorted(rows, key=lambda x: x["tick"])] == sorted({e["tick"] for e in rows}),
            "duplicate timestamp")
    if case == "persistent":
        first = starts[0]["pid"] if starts else -1
        require(any(x["pid"] == first and x["code"] == 70 for x in exits),
                "persistent case lacks first real exit 70")
        require(len([x for x in spawned if x["pid"] == first]) == 6,
                "persistent case lacks all six first-run failed children")
        if len(starts) > 1:
            require(starts[1]["tick"] > next(x["tick"] for x in exits
                    if x["pid"] == first and x["code"] == 70), "restart before measured first exit marker")
            return "FAIL: launchd relaunched after terminal 70"
        return "PASS: no relaunch in bounded window"
    if case == "transient":
        require(len(starts) == 2 and {x["pid"] for x in exits} == {starts[1]["pid"]}
                and [x["code"] for x in exits] == [0] and len(select(rows,"injected_crash")) == 1
                and select(rows,"injected_crash")[0]["pid"] == starts[0]["pid"]
                and starts[0]["tick"] < select(rows,"injected_crash")[0]["tick"] < starts[1]["tick"] and len(spawned) == len(reaped) == len(child_seen) == 1,
                "expected one supervisor crash, restart, then clean exit")
        return "PASS: launchd restarted once; then clean exit"
    if case == "stop":
        require(len(starts) == len(spawned) == len(child_seen) == len(reaped) == len(select(rows,"signal")) == 1
                and [x["code"] for x in exits] == [0], "stop did not end and reap the one synthetic child")
        require(spawned[0]["child"] == reaped[0]["child"] == child_seen[0]["pid"], "stop child identity mismatch")
        return "PASS: original child reaped; no second child/supervisor"
    require(len(starts) == 1 and [x["code"] for x in exits] == [0]
            and len(spawned) == len(reaped) == len(child_seen) == 1, "positive control failed")
    return "PASS: Aqua executes synthetic agent; clean exit not restarted"

def worker(case, mode, directory, app):
    log = directory/"events.jsonl"
    if mode == "child":
        event(log, "child")
        if case == "stop":
            # A sleeping process with no keyboard hooks.
            while True:
                time.sleep(1)
        raise SystemExit(1 if case == "persistent" else 0)
    sys.path.insert(0, str(app))
    event(log, "worker_entry")
    sup = importlib.import_module("lfsupervisor")
    event(log, "supervisor")
    fresh = directory/"entered"
    if case == "transient" and not fresh.exists():
        fresh.touch(exist_ok=False)
        event(log,"injected_crash")
        os.kill(os.getpid(), signal.SIGKILL)   # own synthetic supervisor only, before any child
    class Child(sup.RealChild):
        def wait(self):
            code = super().wait()
            event(log, "reaped", child=self.p.pid, code=code)
            return code
    def spawn(args):
        child = Child([sys.executable, "-I", "-B", str(MARKER), "--internal-child",
                       case, str(directory), str(app)])
        event(log, "spawn", child=child.p.pid, identity=proc_identity(child.p.pid))
        return child
    service = sup.ProcessSupervisor(spawn, lambda: time.monotonic_ns()//1_000_000,
                                    lambda ms: time.sleep(ms/1000))
    def quit_service(sig, frame):
        event(log, "signal", signal=sig)
        service.stop()
    signal.signal(signal.SIGTERM, quit_service)
    endpoint = service.run()
    event(log, "exit", code=endpoint)
    raise SystemExit(endpoint)

def diagnostic(p):
    """Read only this harness' own sinks; publish bounded fixed tags, not raw lines."""
    try:
        fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except OSError:
        return {"available":False}
    with os.fdopen(fd,"rb") as f:
        info=os.fstat(f.fileno())
        if info.st_mode & 0o170000 != 0o100000:
            return {"available":False}
        f.seek(max(0,info.st_size-4096))
        tail=f.read(4096).decode("utf-8",errors="replace")
        types=sorted(set(re.findall(r"(?m)^([A-Za-z][A-Za-z0-9_]{0,63}(?:Error|Exception)):",tail)))
        modules=sorted(set(re.findall(r"(?m)^ModuleNotFoundError: No module named ['\"]([A-Za-z_][A-Za-z0-9_.]{0,63})['\"]$",tail)))
        return dict(available=True,bytes=info.st_size,
                    wrapper_entry="AP7_WRAPPER_ENTRY" in tail, exception_types=types,
                    missing_modules=modules,
                    permission_denied="permission denied" in tail.lower(),
                    executable_missing="no such file or directory" in tail.lower())

def archive(out, case, rows, state, text, directory):
    diagnostics={n:diagnostic(directory/f"{n}.log") for n in ("stdout","stderr")}
    (out/f"{case}.json").write_text(json.dumps(dict(case=case, verification=state,
                                                 observations=rows, final_service=text,
                                                 diagnostics=diagnostics), indent=2)+"\n")

def observe(case, job, app, root, out, domain):
    directory = root/case
    directory.mkdir(mode=0o700)
    label = PREFIX + uuid.uuid4().hex
    target = f"{domain}/{label}"
    launcher = directory/"synthetic-supervisor"
    launcher.write_text("#!/bin/sh\nprintf 'AP7_WRAPPER_ENTRY\\n'\nexec " + " ".join(map(shlex.quote,
        [sys.executable, "-I", "-B", str(MARKER), "--internal-super", case, str(directory), str(app)])) + ' "$@"\n')
    launcher.chmod(0o700)
    plist = directory/"synthetic.plist"
    generated=job(label, str(launcher), throttle_s=THROTTLE)
    # Synthetic harness output only; keep all launchd behaviour keys exact.
    for key,name in (("StandardOutPath","stdout"),("StandardErrorPath","stderr")):
        sink=directory/f"{name}.log"
        os.close(os.open(sink,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600))
        generated[key]=str(sink)
    plist.write_bytes(plistlib.dumps(generated))
    require(cmd("/usr/bin/plutil", "-lint", str(plist)).returncode == 0,"invalid synthetic plist")
    rows = lambda: evidence(directory/"events.jsonl")
    read = lambda: cmd(CTL, "print", target)
    require(read().returncode != 0, "service label already loaded")
    attempted = False
    try:
        attempted = True
        r = cmd(CTL, "bootstrap", domain, str(plist))
        require(r.returncode == 0, f"bootstrap failed ({r.returncode}): {r.stderr.strip()}")
        require(until(lambda: select(rows(), "supervisor"), 12), "Aqua agent did not start")
        if case == "stop":
            require(until(lambda: select(rows(), "child"), 6), "no old child to stop")
            child, = select(rows(),"child")
            require(proc_identity(child["pid"]) is not None, "old child already absent")
            r = cmd(CTL, "kill", "SIGTERM", target)
            require(r.returncode == 0, "synthetic stop signal failed")
        # The upper bound here is the observation timeout, not a product setting.
        require(until(lambda: select(rows(),"exit"), 26), "no terminal event")
        baserows = rows()
        first_end = select(baserows, "exit")[0]
        first_pid = select(baserows, "supervisor")[0]["pid"]
        require(until(lambda: proc_identity(first_pid) is None, 6), "first supervisor still alive")
        until(lambda: False, WINDOW)
        final = read()
        require(final.returncode == 0, "registered service disappeared before observation")
        result = rows()
        state = classify(case, result)
        last = re.findall(r"last exit code\s*=\s*([^\r\n]+)", final.stdout)
        runs = re.findall(r"(?m)^\s*runs\s*=\s*(\d+)", final.stdout)
        require(runs and int(runs[0]) == len(select(result,"supervisor")), "launchctl and ledger runs disagree")
        if case != "persistent" or len(select(result,"supervisor")) == 1:
            require(last and last[0].strip().split()[0] == str(first_end["code"]), "launchctl exit disagrees with terminal receipt")
        archive(out,case,result,state,final.stdout,directory)
        print(case,state,flush=True)
        return state
    except BaseException:
        archive(out,case,rows(),"INCONCLUSIVE",read().stdout,directory)
        raise
    finally:
        if attempted:
            removed = cmd(CTL, "bootout", target)
            present = read()
            still_alive = []
            for item in select(rows(),"supervisor") + select(rows(),"child"):
                current = proc_identity(item["pid"])
                if current and str(MARKER) in current and str(directory) in current:
                    still_alive.append(item["pid"])
            require(removed.returncode == 0 and present.returncode != 0 and not still_alive,
                    f"cleanup unconfirmed; retain {directory}; inspect unique label {target} (PIDs {still_alive})")

def native(root, out):
    require(sys.platform == "darwin" and os.getuid() != 0, "requires unprivileged macOS user")
    rev = cmd("/usr/bin/git","-C",str(root),"rev-parse","HEAD")
    require(rev.returncode == 0 and rev.stdout.strip()==PIN,"checkout does not match reviewed PR")
    changes = cmd("/usr/bin/git","-C",str(root),"status","--porcelain","--untracked-files=all","--","layout-corrector/app")
    require(changes.returncode == 0 and not changes.stdout.strip(),"app source is not clean")
    domain = f"gui/{os.getuid()}"
    if cmd(CTL,"print",domain).returncode != 0:
        print("INCONCLUSIVE: no own Aqua GUI domain; zero registration attempts",file=sys.stderr)
        return 77
    out.mkdir(mode=0o700)
    fixture = Path(tempfile.mkdtemp(prefix="punto-ap7-")).resolve()
    ok = False
    try:
        original = sp.run(["/usr/bin/git","-C",str(root),"archive",PIN,"layout-corrector/app",
                           "layout-corrector/reference/lfengine.py"],
                          capture_output=True, check=True, timeout=15).stdout
        with tarfile.open(fileobj=io.BytesIO(original), mode="r:") as tar:
            for member in tar.getmembers():
                dest = (fixture/member.name).resolve()
                require(dest.is_relative_to(fixture) and (member.isdir() or member.isfile()),
                        "untrusted archive member")
            tar.extractall(fixture, filter="data")
        app = fixture/"layout-corrector/app"
        # Verify the actual child import closure in isolated Python before any
        # bootstrap. This only imports exact source; it launches no engine.
        preflight=cmd(sys.executable,"-I","-B","-c",
                      "import sys; sys.path.insert(0,sys.argv[1]); from lfsupervisor import ProcessSupervisor",str(app))
        if preflight.returncode:
            stderr=fixture/"preflight.stderr.log"
            stderr.write_text(preflight.stderr[-4096:])
            print("AP7_PREFLIGHT="+json.dumps({"exit_code":preflight.returncode,
                  "diagnostic":diagnostic(stderr)},sort_keys=True),file=sys.stderr)
            raise RuntimeError("AP7 import preflight failed before registration")
        sys.path.insert(0,str(app))
        gen = importlib.import_module("lfautostart").launch_agent
        env = {str(a):cmd(*a).stdout.strip() for a in [("/usr/bin/sw_vers",),("/usr/bin/uname","-m")]}
        (out/"environment.json").write_text(json.dumps(dict(rev=PIN,domain=domain, fixture=str(fixture), measurements=env),indent=2)+"\n")
        res = [observe(c,gen,app,fixture,out,domain) for c in ("positive","transient","stop","persistent")]
        ok = True
        return 1 if any(r.startswith("FAIL") for r in res) else 0
    finally:
        if ok:
            shutil.rmtree(fixture)

def selftest():
    s=lambda p,t,k,**v: dict(pid=p, tick=t, kind=k, **v)
    starts=[s(41,1,"supervisor")]
    clean=starts+[s(41,2,"spawn",child=43),s(43,3,"child"),s(41,4,"reaped",child=43),s(41,5,"exit",code=0)]
    require(classify("positive",clean).startswith("PASS"),"positive classifier")
    require(classify("stop",clean+[s(41,6,"signal")]).startswith("PASS"),"stop classifier")
    trans=[s(40,-1,"supervisor"),s(40,0,"injected_crash")]+clean
    require(classify("transient",trans).startswith("PASS"),"transient classifier")
    retry=starts+[s(41,t,"spawn") for t in range(2,8)]+[s(41,8,"exit",code=70)]
    require(classify("persistent",retry).startswith("PASS"),"persistent bounded classifier")
    require(classify("persistent",retry+[s(52,9,"supervisor")]).startswith("FAIL"),"persistent restart classifier")
    for c,r in [("positive",starts),("transient",clean),("stop",clean),("persistent",retry[:-1])]:
        try: classify(c,r)
        except RuntimeError: continue
        raise RuntimeError(f"missing proof accepted: {c}")
    print("9 pure classifier checks passed; no launchctl, subprocess, checkout, or models")
    with tempfile.TemporaryDirectory() as t:
        f=Path(t)/"stderr.log"
        f.write_text("test private payload\nModuleNotFoundError: No module named 'lfengine'\n")
        summary=diagnostic(f)
        require(summary["exception_types"]==["ModuleNotFoundError"]
                and summary["missing_modules"]==["lfengine"]
                and "private payload" not in json.dumps(summary),"safe stderr diagnostics")
        link=Path(t)/"link"
        link.symlink_to(f)
        require(diagnostic(link)=={"available":False},"symlink diagnostic refusal")
    print("2 isolated diagnostic checks passed")

def main():
    if len(sys.argv)==5 and sys.argv[1]=="--internal-child":
        worker(sys.argv[2],"child",Path(sys.argv[3]),Path(sys.argv[4]))
    if len(sys.argv)==6 and sys.argv[1]=="--internal-super" and sys.argv[5]=="--supervisor":
        worker(sys.argv[2],"super",Path(sys.argv[3]),Path(sys.argv[4]))
    p=argparse.ArgumentParser()
    p.add_argument("--selftest",action="store_true")
    p.add_argument("--native",action="store_true")
    p.add_argument("--repo",type=Path)
    p.add_argument("--output",type=Path)
    a=p.parse_args()
    if a.selftest and not a.native: selftest(); return 0
    if not (a.native and a.repo and a.output and not a.selftest): p.error("explicit --native plus --repo and new --output required")
    def cancel(sig, frame):
        raise KeyboardInterrupt(f"driver cancelled: {sig}")
    signal.signal(signal.SIGTERM,cancel)
    return native(a.repo.resolve(),a.output.resolve())

if __name__=="__main__":
    raise SystemExit(main())
