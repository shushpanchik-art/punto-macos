"""Pure module adapter contract. No product import or process launch."""
import ast
import hashlib
from pathlib import Path
from types import SimpleNamespace
import sys

source = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "app/lfsupervisor.py"
raw = source.read_bytes()
pin = hashlib.sha256(raw).hexdigest()
if pin not in ("b75d337f5ca1ada0abe6d6e70effda0aa07705ab9890bfd4caf05d31c50d218a",
               "8e5d6bccd72da252c972f0eb385b032193e7d01b600c25e517c7e027bd444f29"):
    raise SystemExit("unexpected source")
tree = ast.parse(raw)
matches = [n for n in tree.body if isinstance(n, ast.FunctionDef)
           and n.name == "macos_launchd_supervisor_exit"]
if len(matches) != 1:
    raise SystemExit("missing exact module adapter")
env = {"ProcessSupervisor": object, "sys": SimpleNamespace(platform="darwin"),
       "EXIT_GAVE_UP": 70}
exec(compile(ast.Module(body=matches, type_ignores=[]), "<pure adapter>", "exec"), env)
adapter = env["macos_launchd_supervisor_exit"]
class Fake:
    def __init__(self, result=0, error=None, emit_error=None):
        self.result, self.error, self.emit_error = result, error, emit_error
        self.calls = []
    def run(self):
        self.calls.append("run")
        if self.error is not None:
            raise self.error
        return self.result
    def _emit(self, event):
        self.calls.append(event)
        if self.emit_error is not None:
            raise self.emit_error
def check(condition, label):
    if not condition:
        raise AssertionError(label)
    print("PASS", label)
for status in (0, 1, 42, -15):
    fake = Fake(status)
    check(adapter(fake) == status and fake.calls == ["run"], f"preserve ordinary status {status}, one call")
fake = Fake(70)
check(adapter(fake) == 0 and fake.result == 70 and fake.calls == ["run", "launchd_gave_up_70"],
      "internal deliberate 70 retained and reported, external normal exit")
for failure in (RuntimeError("synthetic failure"), KeyboardInterrupt(), SystemExit(3)):
    fake = Fake(error=failure)
    try:
        adapter(fake)
    except BaseException as actual:
        check(actual is failure and fake.calls == ["run"], f"propagate {type(failure).__name__} unchanged")
    else:
        raise AssertionError("failure swallowed")
failure = RuntimeError("synthetic diagnostic failure")
fake = Fake(70, emit_error=failure)
try:
    adapter(fake)
except BaseException as actual:
    check(actual is failure and fake.calls == ["run", "launchd_gave_up_70"],
          "diagnostic failure is not a false clean exit")
else:
    raise AssertionError("diagnostic failure swallowed")
print("9/9")
