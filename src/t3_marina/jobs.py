"""One bounded background command per remote workspace, using Boat's process API."""

import json
import sys
import time

from . import provider as boat

# No environment dumps, process arguments, log contents or arbitrary shell input.
INSPECT = """
cd "$HOME/fleet/app" || exit 1
echo 'VM resources'
df -h .
free -h
ps -eo comm,etime,pcpu,rss --sort=-rss | head -13
if [ -f ../profile ] && [ "$(cat ../profile)" = sail ]; then
  docker ps -a --format '{{.Names}}  {{.Status}}'
fi
echo 'Tracked changes from the VM baseline'
git --no-optional-locks -c core.fsmonitor=false status --short --untracked-files=no | head -80
"""


def start(obj, args, ttl, runtime):
    # Persist uncertainty first. A lost API response must not replay the job
    # or turn the next save/down into a race with a running mutation test.
    job = {"deadline": int(time.time()) + ttl + 90}
    obj["job"] = job
    boat.save(obj)
    response = runtime(
        obj, "exec", "timeout", "--kill-after=10", str(ttl - 30), *args, detach=True
    )
    try:
        data = json.loads(response)
        pid, started = data["pid"], data["startedAt"]
        if (
            data.get("success") is not True
            or type(pid) is not int
            or pid <= 0
            or not isinstance(started, str)
            or not started
        ):
            raise ValueError("Invalid detached process")
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            "Cannot confirm job launch. Check marina inspect before retrying."
        ) from exc
    job.update(pid=pid, startedAt=started)
    boat.save(obj)
    print(
        f"Started job {pid}. Use marina logs for progress or marina wait for the result."
    )


def status(obj):
    job = obj["job"]
    if "pid" not in job:
        raise RuntimeError(
            "Cannot confirm job launch. Wait for the lease to expire before retrying."
        )
    row = boat.query(
        "exec", boat.sid(obj["id"]), "--status", str(job["pid"]), timeout=20
    )
    if (
        not isinstance(row, dict)
        or row.get("success") is not True
        or row.get("known") is not True
        or row.get("pid") != job["pid"]
        or row.get("startedAt") != job["startedAt"]
        or type(row.get("running")) is not bool
    ):
        raise RuntimeError("Job identity unavailable. Check the VM before retrying.")
    return row


def require_idle(obj, state=None):
    """Called only under the task lock. A stopped VM cannot still run a job."""
    job = obj.get("job")
    if not job:
        return
    state = state or boat.state(obj)
    if state in ("stopped", "archived"):
        obj.pop("job")
        boat.save(obj)
        return
    if state not in boat.RUNNING:
        raise RuntimeError(f"Cannot confirm job completion while the VM is {state}")
    if job.get("finished"):
        return
    try:
        row = status(obj)
    except RuntimeError:
        if time.time() <= job["deadline"]:
            raise
        # The bounded timeout and lease have both elapsed, even if the launch
        # response was lost. No process ID is ever reused for a new command.
        obj.pop("job")
        boat.save(obj)
        return
    if row["running"]:
        raise RuntimeError(
            f"Job {job['pid']} is running. Use marina logs or marina wait first."
        )
    job["finished"] = True
    boat.save(obj)


def summary(row):
    if row["running"]:
        return f"Job {row['pid']} running since {row['startedAt']}"
    if row.get("timedOut"):
        return f"Job {row['pid']} timed out"
    if row.get("oomKilled"):
        return f"Job {row['pid']} ran out of memory"
    if row.get("signal"):
        return f"Job {row['pid']} stopped by signal {row['signal']}"
    return f"Job {row['pid']} exited with code {row.get('exitCode')}"


def observe(obj, args):
    """Never acquire a task lock, start a VM or extend its lease."""
    state = boat.state(obj)
    if args.cmd == "inspect":
        print(f"{obj['name']}  {state}", flush=True)
        if state in boat.RUNNING:
            if obj.get("needs_warm"):
                print("Runtime startup incomplete. Retry marina up.", flush=True)
            if obj.get("job"):
                try:
                    print(summary(status(obj)), flush=True)
                except RuntimeError as error:
                    print(str(error), file=sys.stderr)
            boat.execute(obj, INSPECT, timeout=15)
        return
    if state not in boat.RUNNING:
        raise RuntimeError(f"Job logs unavailable. VM is {state}.")
    if not obj.get("job"):
        raise ValueError(
            "No background job in this thread. Use marina exec --detach -- COMMAND."
        )
    end = time.monotonic() + getattr(args, "timeout", 0)
    while True:
        row = status(obj)
        if args.cmd == "logs" or not row["running"]:
            break
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(
                summary(row) + ". Job is still running. Use marina logs or marina wait."
            )
        time.sleep(min(3, remaining))
    print(summary(row), file=sys.stderr)
    for key, stream in (("stdout", sys.stdout), ("stderr", sys.stderr)):
        value = row.get(key) or ""
        if row.get(key + "Truncated") or len(value) > 65536:
            print(f"Showing partial {key} from Boat.", file=sys.stderr)
        for line in value[-65536:].splitlines()[-args.lines :]:
            print(line, file=stream)
    if args.cmd == "wait":
        code = row.get("exitCode")
        if (
            row.get("timedOut")
            or row.get("oomKilled")
            or row.get("signal")
            or type(code) is not int
            or code
        ):
            raise boat.RemoteError(code if type(code) is int else 1)
