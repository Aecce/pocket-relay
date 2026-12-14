"""CI-only file rendezvous between XCUITest and a disposable reply fixture."""
from argparse import ArgumentParser
from pathlib import Path
import time
from uuid import UUID


def wait_for(predicate, deadline, description):
    while True:
        result = predicate()
        if result:
            return result
        if time.monotonic() >= deadline:
            raise TimeoutError(description)
        time.sleep(0.05)


def canonical_uuid(value):
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def rendezvous(app_data, nonce, audit, release, *, timeout=120):
    """Release only the one fixture task named by the UI runner after app exit."""
    if not canonical_uuid(nonce) or not app_data.is_dir():
        raise ValueError("Invalid simulator data directory or rendezvous identifier")
    if release.exists():
        raise ValueError("The fixture release file must not already exist")
    deadline = time.monotonic() + timeout
    marker_name = f"pocket-relay-ack-{nonce}.terminated"

    def find_marker():
        matches = [p for p in app_data.glob(f"*/tmp/{marker_name}") if p.is_file()]
        if len(matches) > 1:
            raise ValueError("More than one test container produced the marker")
        return matches[0] if matches else None

    marker = wait_for(find_marker, deadline, "UI runner did not report app termination")
    task = marker.read_text(encoding="ascii")
    if not canonical_uuid(task):
        raise ValueError("Invalid synthetic request identifier")

    def audit_ready(actions):
        lines = audit.read_text(encoding="ascii").splitlines()
        relevant = [line for line in lines if line.startswith("example_")]
        expected = {f"{action} {task}" for action in actions}
        if len(relevant) != len(set(relevant)) or set(relevant) - expected:
            raise ValueError("Fixture started or recorded an unexpected task")
        return set(relevant) == expected

    initial = ("example_start", "example_dispatch")
    wait_for(lambda: audit_ready(initial), deadline, "Missing pending-ack fixture start")
    release.touch(exist_ok=False)
    wait_for(lambda: audit_ready((*initial, "example_committed")), deadline,
             "The fixture did not commit while the app was terminated")
    complete = marker.with_suffix(".committed")
    staged = marker.with_suffix(".writing")
    staged.write_text(task, encoding="ascii")
    staged.replace(complete)


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("app_data", "audit", "release"):
        parser.add_argument(name, type=Path)
    parser.add_argument("nonce")
    args = parser.parse_args()
    rendezvous(args.app_data, args.nonce, args.audit, args.release)


if __name__ == "__main__":
    main()
