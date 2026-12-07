"""Every uri task that sends the Proxmox API token has follow_redirects: none. ansible.builtin.uri follows a redirect
of a read by default, and takes the Authorization header with it, to any host. Run with `make catalog-test`."""

import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
URI = {"ansible.builtin.uri", "uri"}
# The variables that hold the header with the token, however the key is written.
TOKEN_HEADERS = re.compile(r"""pve_api_headers|updates_pve\s*(\.\s*headers\b|(\[|\.\s*get\s*\()\s*['"]headers['"])""")
FILES = ("roles/*/tasks/**/*.yml", "roles/*/tasks/**/*.yaml", "roles/*/handlers/**/*.yml",
         "roles/*/handlers/**/*.yaml", "playbooks/**/*.yml", "playbooks/**/*.yaml")


def tasks(items):
    """Yield every task in a task list, blocks included."""
    for item in items or []:
        for key in ("block", "rescue", "always"):
            if key in item:
                yield from tasks(item[key])
        yield item


def task_lists(data):
    """The task lists of a task file, or of a playbook's plays."""
    if not isinstance(data, list):
        return []
    plays = [p for p in data if isinstance(p, dict) and ("hosts" in p or "import_playbook" in p)]
    return [p.get(k) for p in plays for k in ("pre_tasks", "tasks", "post_tasks", "handlers")] if plays else [data]


def sends_token(args):
    headers = args.get("headers")
    if isinstance(headers, dict):
        return any(str(name).lower() == "authorization" for name in headers)
    return TOKEN_HEADERS.search(str(headers)) is not None


def uri_args(task, module):
    """The task's options for uri: those under args:, and the module's own over them. None if they can't be read."""
    args, own = task.get("args", {}), task[module]
    own = {} if own is None else own
    return {**args, **own} if isinstance(args, dict) and isinstance(own, dict) else None


def token_calls(data):
    """Yield (name, follow_redirects) for every uri task that sends the token."""
    for task_list in task_lists(data):
        for task in tasks(task_list):
            for module in URI & task.keys():
                args = uri_args(task, module)
                # Arguments written another way (key=value, or a variable) can't be read: counted as sending it.
                if args is None or sends_token(args):
                    yield task.get("name"), None if args is None else args.get("follow_redirects")


def repository_calls():
    for path in sorted({p for pattern in FILES for p in ROOT.glob(pattern)}):
        for name, follow in token_calls(yaml.safe_load(path.read_text())):
            yield str(path.relative_to(ROOT)), name, follow


def test_the_calls_are_found():
    found = {(path, name) for path, name, _ in repository_calls()}
    assert {("roles/proxmox_vm/tasks/main.yml", "List VMs in the cluster"),
            ("roles/proxmox_vm/tasks/wait_task.yml", "Wait for Proxmox to {{ pve_task_what }}"),
            ("roles/updates/tasks/snapshot.yml", "Take the snapshot")} <= found


def uri_defaults(data):
    """Yield every module_defaults entry for uri in a file, at any level (play, block, task)."""
    if isinstance(data, dict):
        defaults = data.get("module_defaults")
        if isinstance(defaults, dict):
            yield from (name for name in defaults if name in URI)
        for value in data.values():
            yield from uri_defaults(value)
    elif isinstance(data, list):
        for item in data:
            yield from uri_defaults(item)


def test_no_uri_defaults():
    """A task could take the token's header from module_defaults, where the check above can't see it."""
    paths = sorted({p for pattern in FILES for p in ROOT.glob(pattern)})
    found = [(str(path.relative_to(ROOT)), name)
             for path in paths for name in uri_defaults(yaml.safe_load(path.read_text()))]
    assert not found, f"module_defaults for uri (set the options on each task instead): {found}"


@pytest.mark.parametrize("text", [
    '- hosts: all\n  module_defaults: {ansible.builtin.uri: {headers: x}}\n  tasks: []',
    '- block: [{name: a, uri: {url: u}}]\n  module_defaults: {uri: {headers: x}}',
])
def test_uri_defaults_are_found(text):
    assert list(uri_defaults(yaml.safe_load(text)))


def test_no_call_with_the_token_follows_a_redirect():
    follows = [(path, name) for path, name, follow in repository_calls() if follow != "none"]
    assert not follows, f"uri tasks that send the API token without follow_redirects: none: {follows}"


@pytest.mark.parametrize("text", [
    '- {name: a, ansible.builtin.uri: {url: u, headers: "{{ pve_api_headers }}"}}',
    '- {name: a, uri: {url: u, headers: "{{ updates_pve.headers }}"}}',
    '- {name: a, ansible.builtin.uri: {url: u, headers: {Authorization: x}}}',
    '- {name: a, ansible.builtin.uri: {url: u, headers: {authorization: x}, follow_redirects: safe}}',
    '- {name: a, ansible.builtin.uri: {url: u, headers: "{{ pve_api_headers | combine(x) }}", follow_redirects: all}}',
    '- block: [{name: b, debug: {}}]\n  rescue: [{name: a, uri: {headers: "{{ pve_api_headers }}"}}]',
    '- block: []\n  always: [{name: a, uri: {headers: "{{ pve_api_headers }}"}}]',
    '- hosts: all\n  tasks: [{name: a, uri: {headers: "{{ pve_api_headers }}"}}]',
    '- hosts: all\n  handlers: [{name: a, uri: {headers: "{{ pve_api_headers }}"}}]',
    '- {name: a, ansible.builtin.uri: "url=u"}',
    '- {name: a, ansible.builtin.uri: {url: u}, args: {headers: "{{ pve_api_headers }}"}}',
    '- {name: a, uri: null, args: {url: u, headers: {Authorization: x}}}',
    '- {name: a, uri: {url: u}, args: "{{ options }}"}',
    '- {name: a, uri: {url: u, headers: "{{ updates_pve[\'headers\'] }}"}}',
    "- {name: a, uri: {url: u, headers: '{{ updates_pve[\"headers\"] }}'}}",
    '- {name: a, uri: {url: u, headers: "{{ updates_pve.get(\'headers\') }}"}}',
    '- {name: a, uri: {url: u, headers: "{{ updates_pve.get (\'headers\') }}"}}',
    '- {name: a, uri: {url: u, headers: "{{ updates_pve . get(\'headers\') }}"}}',
])
def test_a_call_that_would_follow_a_redirect_is_flagged(text):
    assert [name for name, follow in token_calls(yaml.safe_load(text)) if follow != "none"] == ["a"]


@pytest.mark.parametrize("text", [
    '- {name: a, uri: {url: u, headers: "{{ pve_api_headers }}", follow_redirects: none}}',
    '- {name: a, ansible.builtin.uri: {url: u, headers: {Authorization: x}, follow_redirects: none}}',
    '- {name: a, ansible.builtin.uri: {url: u}}',
    '- {name: a, ansible.builtin.uri: {url: u, headers: {Accept: text/plain}}}',
    '- {name: a, ansible.builtin.debug: {msg: "{{ pve_api_headers }}"}}',
    '- {name: a, uri: {url: u}, args: {headers: "{{ pve_api_headers }}", follow_redirects: none}}',
])
def test_a_call_that_is_fine_passes(text):
    assert not [name for name, follow in token_calls(yaml.safe_load(text)) if follow != "none"]
