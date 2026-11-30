"""Which servers set their own SSH key settings, as Ansible itself reads the inventory.

ansible-inventory reads the saved inventory the way a run does (the same inventory file, the same Vault password
file, the same environment, and the playbooks' folder, whose group_vars/ and host_vars/ outrank the inventory's):
group_vars/ and host_vars/ next to it, groups of the same name in several places
merged into one, child groups shared between groups. Two answers are read: each host's merged variables
(--list), and the all group's own (--list --export). A host sets its own SSH key settings when one of SSH_KEY_VARS
has a value for it other than all's, or has one when all has none.

all's own values are the Defaults page's only if nothing overrides them: a file in group_vars/all/ outranks the
vars hosts.yml gives all (where the web UI saves the Defaults page), and would give every server keys other than
those the Run page shows. So all's values as Ansible reads them are compared with hosts.yml's own (all_differs).

The output can hold the Vault's values decrypted. It is read in memory only, and all that is kept of it is which
of SSH_KEY_VARS each host sets; it is never logged, and nothing ansible-inventory prints on stderr is read at all.
"""

import hashlib
import json
import logging
import os
import selectors
import signal
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import Settings
from .store import load_yaml

# The variables that decide a server's SSH keys (roles/common/tasks/ssh_keys.yml, and the web UI's key): one with
# a value of its own for a server makes the keys the Run page shows wrong for that server.
SSH_KEY_VARS = frozenset({"github_user", "github_keys_url", "admin_extra_ssh_keys", "ssh_keys_exclusive",
                          "authorize_ui_key", "webui_authorize_ui_key"})
TIMEOUT = 30  # longest ansible-inventory may take, both answers together
MAX_OUTPUT = 32 * 1024 * 1024  # an answer longer than this fails the check
STOP_WAIT = 2  # how long to wait for a stopped ansible-inventory to end
MAX_ENTRIES = 20000  # files and folders the fingerprint may look at; more fails the check
FAILED_TTL = 30  # a failed check may be shown again for this long when the answer is only shown
KEPT = 4  # answers kept: the saved inventory's, and a few with a VMs page run's own inventory
FAILED = "The web UI couldn't check which servers set their own SSH key settings."
log = logging.getLogger("usas_web")


class TooMany(Exception):
    """The fingerprint would look at more than MAX_ENTRIES entries."""


class CheckFailed(Exception):
    """ansible-inventory failed, timed out or printed something unreadable (why: a fixed phrase, for the log)."""

    def __init__(self, why: str):
        self.why = why


@dataclass(frozen=True)
class KeySettings:
    """Per host, the SSH key variables it sets other than all's; hosts is None if the check failed. all_differs:
    the SSH key variables all has, as Ansible reads it, other than hosts.yml's all vars (the Defaults page's)."""

    hosts: dict[str, frozenset[str]] | None
    all_differs: frozenset[str] = frozenset()

    @property
    def checked(self) -> bool:
        return self.hosts is not None

    def own(self, names: Iterable[str]) -> list[str] | None:
        """The names that set their own SSH key settings, in order; None if they couldn't be checked."""
        if self.hosts is None:
            return None
        return [name for name in names if self.hosts.get(name)]


def plain(value: Any) -> Any:
    """A value as ansible-inventory prints it, without the {"__ansible_unsafe": ...} it wraps a !unsafe string in:
    the web UI writes the Defaults page's text as !unsafe and reads it back as plain text, and a value written by
    hand may have no tag. (The one key setting whose text may be a template, the keys URL, the web UI writes
    without the tag; the same text written by hand with the tag counts as the same value.)"""
    if isinstance(value, dict):
        if len(value) == 1 and "__ansible_unsafe" in value:
            return plain(value["__ansible_unsafe"])
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    return value


def own_vars(merged: dict[str, Any], all_vars: dict[str, Any]) -> frozenset[str]:
    """The SSH key variables of a host's merged variables that don't come from all: a value other than all's, or
    one where all has none."""
    return frozenset(name for name in SSH_KEY_VARS
                     if name in merged and (name not in all_vars or plain(merged[name]) != plain(all_vars[name])))


def parse(listed: bytes, exported: bytes, saved: dict[str, Any]) -> KeySettings:
    """Each host's own SSH key variables, from ansible-inventory --list and --list --export, and those all has
    other than saved (hosts.yml's all vars); CheckFailed if either answer isn't what ansible-inventory prints (any
    error reading it, a nesting too deep for Python included)."""
    try:
        merged = json.loads(listed)["_meta"]["hostvars"]
        all_group = json.loads(exported)["all"]
        all_vars = all_group.get("vars", {}) if isinstance(all_group, dict) else None
        if not isinstance(merged, dict) or not isinstance(all_vars, dict):
            raise CheckFailed("printed something unreadable")
        found: dict[str, frozenset[str]] = {}
        for host, host_vars in merged.items():
            if not isinstance(host_vars, dict):
                raise CheckFailed("printed something unreadable")
            own = own_vars(host_vars, all_vars)
            if own:
                found[str(host)] = own
        return KeySettings(found, own_vars(all_vars, saved) | own_vars(saved, all_vars))
    except CheckFailed:
        raise
    except Exception:  # whatever it printed: never "no server sets its own"
        raise CheckFailed("printed something unreadable") from None


def read_regular(path: Path) -> bytes | None:
    """A regular file's bytes, following links; None for anything else (a FIFO, socket or device, which a read
    could block on). OSError if it can't be read."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks = []
        while chunk := os.read(fd, 1 << 20):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def saved_all_vars(path: Path) -> dict[str, Any]:
    """The SSH key variables hosts.yml gives all (where the web UI saves the Defaults page); CheckFailed if it
    can't be read."""
    try:
        inventory = load_yaml(path.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        raise CheckFailed("couldn't be compared with hosts.yml, which can't be read") from None
    body = inventory.get("all") if isinstance(inventory, dict) else None
    found = body.get("vars") if isinstance(body, dict) else None
    return {k: v for k, v in found.items() if k in SSH_KEY_VARS} if isinstance(found, dict) else {}


class KeySettingsCheck:
    """Asks ansible-inventory which hosts set their own SSH key settings. An answer is reused while nothing it
    depends on changed (fingerprint); a failure only for FAILED_TTL seconds, and only when fresh is False. One check
    runs at a time. If something it would read can't be read, the check fails without asking."""

    def __init__(self, settings: Settings, environment: Callable[[], dict[str, str]],
                 clock: Callable[[], float] = time.monotonic):
        self.settings = settings
        self.command = settings.ansible_inventory
        # Where the runs' playbooks are: Ansible reads group_vars/ and host_vars/ beside them too.
        self.playbook_dir = settings.project_dir / "playbooks"
        self.environment = environment
        self.clock = clock
        self.timeout: float = TIMEOUT
        self._lock = threading.Lock()
        self._kept: dict[str, tuple[float, KeySettings]] = {}

    def fingerprint(self, inventories: tuple[Path, ...] = ()) -> str:
        """A hash of everything the answer depends on that the web UI or a hand edit can change: every file
        under the inventory folder, the playbooks' group_vars/ and host_vars/, the extra inventories (and the
        group_vars/ and host_vars/ beside them) and the Vault password file (never kept or shown). Linked files
        and folders are followed, as Ansible does."""
        return self._fingerprint(inventories)[0]

    def _fingerprint(self, inventories: tuple[Path, ...]) -> tuple[str, str]:
        """The fingerprint, and why the check can't be trusted to ask ("" if it can): something it should read
        couldn't be read, or the folders hold more than MAX_ENTRIES entries."""
        digest = hashlib.sha256()
        unreadable = False
        entries = 0
        # Each real folder's contents, hashed once however many links lead to it (a tree of links to links
        # would otherwise be read once per path through it).
        folders: dict[str, str] = {}

        def note(label: str, kind: str, data: bytes = b"") -> None:
            digest.update(f"{label}\0{kind}\0{len(data)}\0".encode())
            digest.update(data)

        def file_kind(path: Path) -> str:
            """A file as its fingerprint holds it: where it resolves to, and its contents' hash."""
            nonlocal unreadable
            # Where a link leads counts too, not only what it leads to.
            real = os.path.realpath(path)
            try:
                data = read_regular(path)
            except OSError as exc:
                unreadable = True
                return f"unreadable {exc.errno} {real}"
            if data is None:
                return f"special {real}"  # not read: Ansible reads only files
            return f"file {real} {hashlib.sha256(data).hexdigest()}"

        def folder_hash(folder: Path, real: str, ancestors: tuple[str, ...]) -> str:
            """The hash of a real folder's contents, each entry with the path it resolves to (and a folder's own
            hash); worked out once per real folder. A link back up to a folder it is inside (ancestors) is
            noted, not followed."""
            nonlocal unreadable, entries
            if real in folders:
                return folders[real]
            inner = hashlib.sha256()
            try:
                names = sorted(os.listdir(folder))
            except OSError as exc:
                unreadable = True
                names = []
                inner.update(f"unreadable {exc.errno}\0".encode())
            for name in names:
                entries += 1
                if entries > MAX_ENTRIES:
                    raise TooMany
                path = folder / name
                try:
                    mode = os.stat(path).st_mode  # follows links
                except OSError as exc:  # a broken link, or no access
                    unreadable = True
                    kind = f"unreadable {exc.errno}"
                else:
                    if stat.S_ISDIR(mode):
                        child = os.path.realpath(path)
                        if child in ancestors or child == real:
                            kind = f"loop {child}"
                        else:
                            kind = f"folder {child} {folder_hash(path, child, (*ancestors, real))}"
                    else:
                        kind = file_kind(path)
                inner.update(f"{name}\0{kind}\0".encode())
            folders[real] = inner.hexdigest()
            return folders[real]

        def add_tree(label: str, folder: Path, required: bool) -> None:
            """A folder under the path it is reached by, with the path it resolves to and its contents' hash:
            moving a link from one folder to another changes the fingerprint even if both were read already."""
            nonlocal unreadable
            if not os.path.lexists(folder):
                if required:
                    note(label, "missing")
                return
            if not os.path.isdir(folder):  # a broken link, or not a folder
                unreadable = True
                note(label, "not a folder")
                return
            real = os.path.realpath(folder)
            note(label, f"folder {real} {folder_hash(folder, real, ())}")

        try:
            add_tree("inventory", self.settings.inventory_file.parent, True)
            for name in ("group_vars", "host_vars"):
                add_tree(f"playbooks {name}", self.playbook_dir / name, False)
            for path in inventories:
                note(f"-i {path}", file_kind(path))
                for name in ("group_vars", "host_vars"):
                    add_tree(f"-i {path} {name}", path.parent / name, False)
            note("vault password", file_kind(self.settings.vault_password_file))
        except TooMany:
            return f"too many {MAX_ENTRIES}", f"wasn't asked: its folders hold more than {MAX_ENTRIES} entries"
        return digest.hexdigest(), "wasn't asked: a file it would read can't be read" if unreadable else ""

    def check(self, inventories: tuple[Path, ...] = (), fresh: bool = False) -> KeySettings:
        """Which hosts of the saved inventory (and inventories, such as a VMs page run's) set their own SSH key
        settings. fresh: always ask ansible-inventory again."""
        with self._lock:
            key, problem = self._fingerprint(inventories)
            hit = self._kept.get(key)
            if problem:
                # Nothing can be trusted under this fingerprint (its folders couldn't all be read): never an
                # answer from the cache or the no-inventory shortcut. A failure is only logged again after
                # FAILED_TTL or when asked fresh.
                if hit is None or hit[1].checked or fresh or self.clock() - hit[0] > FAILED_TTL:
                    log.warning("%s ansible-inventory %s.", FAILED, problem)
                    self._keep(key, KeySettings(None))
                return KeySettings(None)
            if hit is not None and not fresh and (hit[1].checked or self.clock() - hit[0] <= FAILED_TTL):
                return hit[1]
            if not self.settings.inventory_file.exists() and not inventories:
                answer = KeySettings({})  # nothing saved yet: no servers
            else:
                try:
                    answer = self._ask(inventories)
                except CheckFailed as exc:
                    log.warning("%s ansible-inventory %s.", FAILED, exc.why)
                    answer = KeySettings(None)
                except Exception as exc:  # never "no server sets its own"
                    log.warning("%s ansible-inventory failed unexpectedly (%s).", FAILED, type(exc).__name__)
                    answer = KeySettings(None)
            # Kept under the inventory as it was before the check: a change made meanwhile asks again.
            self._keep(key, answer)
            return answer

    def _keep(self, key: str, answer: KeySettings) -> None:
        self._kept.pop(key, None)
        self._kept[key] = (self.clock(), answer)
        while len(self._kept) > KEPT:
            self._kept.pop(next(iter(self._kept)))

    def _ask(self, inventories: tuple[Path, ...]) -> KeySettings:
        s = self.settings
        saved = saved_all_vars(s.inventory_file)
        argv = [self.command, "-i", str(s.inventory_file)]
        for path in inventories:
            argv += ["-i", str(path)]
        argv += ["--playbook-dir", str(self.playbook_dir), "--vault-password-file", str(s.vault_password_file),
                 "--list"]
        env = self.environment()
        deadline = time.monotonic() + self.timeout
        procs: list[subprocess.Popen] = []
        try:
            for extra in ([], ["--export"]):
                # Both at once; stderr is never read (it can quote the inventory's values).
                procs.append(subprocess.Popen(argv + extra, cwd=s.project_dir, env=env, stdin=subprocess.DEVNULL,
                                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                              start_new_session=True))
            outputs = self._read(procs, deadline)
            for proc in procs:
                returncode = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
                if returncode != 0:
                    raise CheckFailed(f"exited with {returncode}")
        except subprocess.TimeoutExpired:
            raise CheckFailed(f"took longer than {self.timeout:g} seconds") from None
        except OSError:
            raise CheckFailed("couldn't be started") from None
        finally:
            stop(procs)
        return parse(*outputs, saved)

    def _read(self, procs: list[subprocess.Popen], deadline: float) -> list[bytes]:
        """Both answers, read together until each one's output ends; CheckFailed past the deadline or if one is
        longer than MAX_OUTPUT."""
        chunks: list[list[bytes]] = [[] for _ in procs]
        sizes = [0] * len(procs)
        with selectors.DefaultSelector() as selector:
            for i, proc in enumerate(procs):
                selector.register(proc.stdout, selectors.EVENT_READ, i)  # type: ignore[arg-type] (stdout=PIPE)
            while selector.get_map():
                left = deadline - time.monotonic()
                if left <= 0:
                    raise CheckFailed(f"took longer than {self.timeout:g} seconds")
                for key, _ in selector.select(left):
                    data = os.read(key.fd, 1 << 16)
                    if not data:
                        selector.unregister(key.fileobj)
                        continue
                    chunks[key.data].append(data)
                    sizes[key.data] += len(data)
                    if sizes[key.data] > MAX_OUTPUT:
                        raise CheckFailed(f"printed more than {MAX_OUTPUT} bytes")
        return [b"".join(c) for c in chunks]


def stop(procs: list[subprocess.Popen]) -> None:
    """Ends every process group started (whatever is left in it, even when its first process has ended), waits
    briefly for them, and closes the pipes: a process that left its group and still holds one can't hold the
    check up."""
    for proc in procs:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:  # nothing left in it
            pass
    for proc in procs:
        try:
            proc.wait(timeout=STOP_WAIT)
        except subprocess.TimeoutExpired:  # pragma: no cover (SIGKILL ends it)
            pass
        if proc.stdout is not None:
            proc.stdout.close()
