import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { formData, post } from "../api";
import { HostResults } from "../components/HostResults";
import { Icon } from "../components/Icons";
import { KeysTable, keysProblem, TemplatedKeys } from "../components/KeysTable";
import { LogView } from "../components/LogView";
import { ErrorMessage, Loading, Notice, PageHead, StatusBadge } from "../components/Parts";
import { useData } from "../data";
import { duration, isoTime, plural, runOptions, when } from "../format";
import { Link, useRouter } from "../router";
import type {
  ApplyInfo, IsoPlan, K8sRunCluster, K8sTarget, Notice as NoticeT, Run, RunDetailData, RunKeys, RunPageData,
} from "../types";
import { RunsTable } from "./Overview";
import { ScheduleForm } from "./Updates";

export function RunPage() {
  // Try again asks the server for a fresh download of the SSH keys; the first load may show one of a moment ago.
  const [path, setPath] = useState("/api/run");
  const page = useData<RunPageData>(path);
  const { navigate } = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [chosen, setChosen] = useState<string | null>(null);
  const [check, setCheck] = useState(false);
  // The keys the server answered a refused run with: newer than the page's.
  const [refusedKeys, setRefusedKeys] = useState<RunKeys | null>(null);
  const { data } = page;

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    const reply = await post<{ redirect?: string; error?: string; keys?: RunKeys }>("/api/run",
      formData(event.currentTarget));
    setBusy(false);
    if (reply.ok && reply.data.redirect) {
      navigate(reply.data.redirect);
    } else {
      if (reply.data.keys) setRefusedKeys(reply.data.keys);
      setError(reply.data.error ?? `The server answered ${reply.status}.`);
    }
  };
  const tryAgain = () => {
    setRefusedKeys(null);
    setError(null);
    setPath("/api/run?keys=fresh");
    page.reload();
  };

  if (!data) return <><PageHead title="Run a playbook" /><Loading error={page.error} /></>;
  const missing = data.steps.filter((s) => !s.done);
  const playbook = data.playbooks.find((p) => p.key === chosen) ?? data.playbooks[0];
  const keys = refusedKeys ?? data.keys;
  return (
    <>
      <PageHead title="Run a playbook" crumb="Playbooks" />
      {missing.length ? (
        <Notice notice={{ kind: "warning", message: "Some steps aren't done yet; the run will probably fail:" }}>
          <ul>{missing.map((s) => <li key={s.label}><Link href={s.href}>{s.label}</Link></li>)}</ul>
        </Notice>
      ) : null}
      {data.current_run ? (
        <Notice notice={{ kind: "warning", message: "A run is going. Only one runs at a time." }}>
          <p><Link href={`/runs/${data.current_run.id}`}>Open the {data.current_run.action} run</Link></p>
        </Notice>
      ) : null}
      <ErrorMessage message={error} />
      <p className="lead">
        <strong>Provisioning creates VMs and the installer wipes their disks; the baseline changes SSH and the
        firewall.</strong> Run against one server first (Limit), and try check mode before a real run.
      </p>
      <IsoPlanCard plan={data.iso_plan} />
      {data.kubernetes?.clusters.length ? (
        <KubernetesRuns clusters={data.kubernetes.clusters} actions={data.kubernetes.actions} />
      ) : null}
      <form className="card" method="post" action="/api/run" noValidate onSubmit={submit}>
        <fieldset className="card-body fieldset">
          <legend>What to run</legend>
          <div className="choices">
            {data.playbooks.map((p, i) => (
              <div className="choice" key={p.key}>
                <input type="radio" id={`pb-${p.key}`} name="playbook" value={p.key} defaultChecked={i === 0}
                       aria-describedby={`pb-${p.key}-help`} onChange={() => setChosen(p.key)} />
                <div>
                  <label htmlFor={`pb-${p.key}`}>{p.key}</label>
                  <p className="help" id={`pb-${p.key}-help`}>
                    {p.description} (<code>{p.playbook}{p.extra.length ? ` ${p.extra.join(" ")}` : ""}</code>)
                  </p>
                </div>
              </div>
            ))}
          </div>
        </fieldset>
        <fieldset className="card-body fieldset">
          <legend>Options</legend>
          <div className="fields">
            <div className="check-field">
              <div className="check">
                <input type="checkbox" id="check" name="check" aria-describedby="check-help"
                       onChange={(e) => setCheck(e.target.checked)} />
                <label htmlFor="check">Check mode</label>
              </div>
              <p className="help" id="check-help">(<code>--check</code>) report what would change without changing it</p>
            </div>
            <div className="check-field">
              <div className="check">
                <input type="checkbox" id="diff" name="diff" aria-describedby="diff-help" />
                <label htmlFor="diff">Show differences</label>
              </div>
              <p className="help" id="diff-help">(<code>--diff</code>) show file changes</p>
            </div>
            <div className="field">
              <label htmlFor="limit">Limit</label>
              <input type="text" id="limit" name="limit" list="names" className="mono" spellCheck={false}
                     autoComplete="off" aria-describedby="limit-help" />
              <datalist id="names">{data.names.map((n) => <option key={n} value={n} />)}</datalist>
              <p className="help" id="limit-help">
                (<code>--limit</code>) servers or groups, separated by commas; empty runs on all of them.
                {data.names.length ? ` Known: ${data.names.join(", ")}.` : ""}
              </p>
            </div>
          </div>
        </fieldset>
        {/* Always there, so screen readers announce the keys when a run that installs them is chosen. */}
        <div aria-live="polite">
          {playbook?.writes_keys && keys ? <RunKeysPart keys={keys} check={check} onRetry={tryAgain} /> : null}
        </div>
        <div className="card-foot">
          <button type="submit" className="button" aria-disabled={busy || undefined}>
            <Icon name="play" />Start the run
          </button>
        </div>
      </form>
    </>
  );
}

// The SSH keys a run that puts them on the servers would install, what needs a look before a real run, and the
// tick that says they are the right ones. The server downloads them again when the run starts and refuses it if
// they aren't the ones ticked for.
function RunKeysPart({ keys, check, onRetry }: { keys: RunKeys; check: boolean; onRetry: () => void }) {
  const { warnings } = keys;
  const problem = keysProblem(keys);
  return (
    <section className="card-body" aria-labelledby="run-keys-heading">
      <h2 id="run-keys-heading">The SSH keys this run installs</h2>
      {keys.no_keys ? (
        <Notice notice={{ kind: "error", message: "There are no SSH keys to install." }}>
          <p>
            A real run would stop at its check that there are keys, so it can't start. Enter a GitHub user or extra
            keys on the <Link href="/defaults">Defaults page</Link>, or authorize the web UI's own key there. A run in
            check mode can start.
          </p>
        </Notice>
      ) : keys.blocked ? (
        <Notice notice={{ kind: "error", message: `The SSH keys couldn't be downloaded: ${keys.error}` }}>
          <p>
            A real run would stop at the same download, so it can't start until they can be downloaded. A run in check
            mode can.
          </p>
          <div className="actions">
            <button type="button" className="button secondary" onClick={onRetry}>Try again</button>
          </div>
        </Notice>
      ) : (
        <>
          <p className="help">
            The admin user's <code>authorized_keys</code> on the servers end up holding exactly these keys
            (<code>ssh_keys_exclusive</code> removes any other).
          </p>
          {problem && !warnings.no_github_keys && !warnings.none_for_others ? (
            <Notice notice={{ kind: "warning", message: problem }} />
          ) : null}
          {keys.keys.length ? <KeysTable keys={keys} id="run-keys" /> : null}
          <div id="run-keys-warnings">
            <TemplatedKeys keys={keys} />
            {warnings.no_github_keys ? (
              <Notice notice={{ kind: "warning", message: `${keys.github_user} has no public keys on GitHub: only the ${
                ""}keys above would be left on the servers. Check the GitHub user on the Defaults page.` }} />
            ) : null}
            {warnings.changed ? (
              <Notice notice={{ kind: "warning", message: `These keys are different from the ones ${
                plural(warnings.changed.servers.length, "server", "servers")} got at their last run from the web UI (${
                warnings.changed.servers.join(", ")}).` }}>
                {warnings.changed.added.length ? (
                  <p>Added: {warnings.changed.added.map((f, i) => (
                    <span key={f}>{i ? ", " : ""}<code className="fp">{f}</code></span>))}</p>
                ) : null}
                {warnings.changed.removed.length ? (
                  <p>Removed: {warnings.changed.removed.map((f, i) => (
                    <span key={f}>{i ? ", " : ""}<code className="fp">{f}</code></span>))}</p>
                ) : null}
              </Notice>
            ) : null}
            {warnings.unknown ? (
              <Notice notice={{ kind: "warning", message: `${
                plural(warnings.unknown.length, "server has", "servers have")} never had keys from the web UI (${
                warnings.unknown.join(", ")}): check that these are the keys ${
                warnings.unknown.length === 1 ? "it" : "they"} should accept.` }} />
            ) : null}
            {warnings.own_settings ? (
              <Notice notice={{ kind: "warning", message: ownSettingsText(warnings.own_settings) }} />
            ) : null}
            {warnings.all_settings ? (
              <Notice notice={{ kind: "warning", message: `The inventory's own settings for every server differ from ${
                ""}the Defaults page's (${warnings.all_settings.join(", ")}): the keys shown don't apply to any ${
                ""}server, and the web UI won't remember the keys this run installs.` }}>
                <p>
                  A file in <code>group_vars/all/</code> next to the inventory sets {warnings.all_settings.length === 1
                    ? "this variable" : "these variables"}, and Ansible uses its values over the Defaults page's.
                  Remove {warnings.all_settings.length === 1 ? "it" : "them"} there, or check that the keys{" "}
                  {warnings.all_settings.length === 1 ? "it gives" : "they give"} are yours.
                </p>
              </Notice>
            ) : null}
            {warnings.own_unchecked ? (
              <Notice notice={{ kind: "warning", message: "The web UI couldn't check which servers set their own " +
                "SSH key settings, so it can't tell whether these keys apply to every server, and it won't remember " +
                "the keys this run installs." }}>
                <p>
                  Ansible couldn't read the inventory, or took longer than 30 seconds. If you edited it by hand (its
                  groups, group_vars or host_vars), check it; otherwise try again.
                </p>
                <div className="actions">
                  <button type="button" className="button secondary" onClick={onRetry}>Try again</button>
                </div>
              </Notice>
            ) : null}
            {warnings.none_for_others ? (
              <Notice notice={{ kind: "warning", message: "There are no SSH keys here for the other servers: those " +
                "without their own key settings would get no keys, and the playbook stops for them at its check " +
                "that there are keys." }}>
                <p>
                  Enter a GitHub user or extra keys on the <Link href="/defaults">Defaults page</Link>, or authorize
                  the web UI's own key there.
                </p>
              </Notice>
            ) : null}
          </div>
          {keys.confirm && !check ? (
            <>
              <input type="hidden" name="keys_digest" value={keys.digest} />
              <div className="check" key={keys.digest}>
                <input type="checkbox" id="keys-confirm" name="keys_confirm" aria-describedby="run-keys-warnings" />
                <label htmlFor="keys-confirm">These are my keys</label>
              </div>
            </>
          ) : null}
          {keys.confirm && check ? (
            <p className="help">A check run changes nothing on the servers: it needs no tick.</p>
          ) : null}
        </>
      )}
    </section>
  );
}

// The servers for which Ansible reads SSH key variables other than the Defaults page's (from their entry, a group
// they are in, group_vars or host_vars): the playbook uses theirs.
function ownSettingsText(names: string[]): string {
  const one = names.length === 1;
  return `${plural(names.length, "server sets its", "servers set their")} own SSH key settings (${names.join(", ")}), ${
    ""}in the inventory's groups, group_vars or host_vars: the keys shown don't apply to ${
    one ? "it" : "them"}, and the web UI doesn't remember the keys ${one ? "it gets" : "they get"}.`;
}

// playbooks/kubernetes.yml for one cluster of the Defaults page: always a check run first (--check --diff), whose
// page then offers the real run. Nothing here reads or writes the cluster itself.
function KubernetesRuns({ clusters, actions }: { clusters: K8sRunCluster[]; actions: { key: string; label: string }[] }) {
  const { navigate } = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    const reply = await post<{ redirect?: string; error?: string }>("/api/kubernetes/run",
      formData(event.currentTarget, (event.nativeEvent as SubmitEvent).submitter));
    setBusy(false);
    if (reply.ok && reply.data.redirect) navigate(reply.data.redirect);
    else setError(reply.data.error ?? `The server answered ${reply.status}.`);
  };
  return (
    <section className="card" aria-labelledby="k8s-runs-heading">
      <div className="card-body">
        <h2 id="k8s-runs-heading">Kubernetes clusters</h2>
        <p>
          <code>playbooks/kubernetes.yml</code> for one cluster: install builds it or adds new members, upgrade moves
          it to the version on the Defaults page, one node at a time. Each starts as a check run, which changes
          nothing; its page then offers the real run for 30 minutes. Run the baseline on new members first.
        </p>
        <ErrorMessage message={error} id="k8s-run-error" />
      </div>
      {clusters.map((c) => (
        <form key={c.cluster} className="card-body fieldset k8s-run" method="post" action="/api/kubernetes/run"
              noValidate onSubmit={submit} aria-labelledby={`k8s-${c.cluster}-heading`}>
          <h3 id={`k8s-${c.cluster}-heading`}>{c.cluster}</h3>
          <input type="hidden" name="cluster" value={c.cluster} />
          <p className="help">
            {c.version ? <>k3s <code>{c.version}</code>. </> : null}
            Members: {c.members.length ? c.members.join(", ") : "none yet"}.
          </p>
          {c.needs.length ? (
            <p className="help">Before a run it needs {c.needs.join(", ")}.</p>
          ) : (
            <div className="actions">
              {actions.map((a) => (
                <button key={a.key} type="submit" name="action" value={a.key} className="button secondary"
                        aria-disabled={busy || undefined} title={a.label}
                        aria-label={`Check ${a.key}${a.key === "upgrade" && c.version ? ` to ${c.version}` : ""} for cluster ${c.cluster}`}>
                  <Icon name="play" />Check {a.key}{a.key === "upgrade" && c.version ? ` to ${c.version}` : ""}
                </button>
              ))}
            </div>
          )}
        </form>
      ))}
    </section>
  );
}

// Where build-installer puts the installer ISO for the servers (worked out by the playbooks' own code).
function IsoPlanCard({ plan }: { plan: IsoPlan }) {
  const builders = plan.builders.length;
  return (
    <section className="card" aria-labelledby="iso-plan-heading">
      <div className="card-body">
        <h2 id="iso-plan-heading">Where build-installer puts the installer ISOs and cloud images</h2>
        {plan.pairs.length ? (
          <p>
            ISO storage <code>{plan.storage}</code>
            {plan.shared ? " is shared by the cluster: each ISO is built once, on " : " is each node's own: each ISO is built on "}
            {builders === 1 ? "one node" : `${builders} nodes`}, one per Ubuntu release the servers there install. A cloud
            image is downloaded the same way, into the storage's Import folder. A node already holding the current
            ISO or image is skipped.
          </p>
        ) : <p>No server has a node yet: add servers on the <Link href="/servers">Servers</Link> page.</p>}
        {!plan.known && plan.pairs.length ? (
          <p className="help">
            Test the connection on the <Link href="/proxmox">Proxmox</Link> page to find out whether {plan.storage} is
            shared; until then it is shown as each node's own. The playbooks ask Proxmox again when they run.
          </p>
        ) : null}
      </div>
      {plan.pairs.length ? (
        <div className="table-wrap" tabIndex={0} role="region" aria-labelledby="iso-plan-caption">
          <table>
            <caption id="iso-plan-caption" className="visually-hidden">The nodes the servers use, and which node builds
              each installer ISO, or downloads each cloud image, they need</caption>
            <thead>
              <tr>
                <th scope="col">Node</th>
                <th scope="col">Servers</th>
                <th scope="col">ISO storage</th>
                <th scope="col">Installer ISO or cloud image</th>
                <th scope="col">Built by</th>
              </tr>
            </thead>
            <tbody>
              {plan.pairs.map((p) => (
                <tr key={`${p.node}/${p.storage}/${p.iso}`}>
                  <th scope="row"><code>{p.node}</code>{p.address ? null : <span className="help"> (no SSH address yet)</span>}</th>
                  <td>{p.servers.join(", ")}</td>
                  <td><code>{p.storage}</code>{p.shared ? " (shared)" : ""}</td>
                  <td><code>{p.iso}</code>{p.image ? " (cloud image)" : ""}</td>
                  <td>{p.built_by === p.node ? "this node" : <code>{p.built_by}</code>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {plan.pairs.length ? (
        <div className="card-body">
          <p className="help">
            With a limit, only the servers in it count, and a node builds only if it is in the limit too (add its
            name, such as <code>{plan.pairs[0].node}</code>); a node left out is skipped, and the run says so.
          </p>
        </div>
      ) : null}
    </section>
  );
}

export function RunsPage() {
  const { data, error } = useData<{ runs: RunDetailData["run"][] }>("/api/runs");
  return (
    <>
      <PageHead title="Run history" crumb="Playbooks"
                actions={
                  <>
                    <a className="button secondary" href="/audit.jsonl" download>
                      <Icon name="download" />Download the audit log
                    </a>
                    <Link className="button" href="/run"><Icon name="play" />Run a playbook</Link>
                  </>
                } />
      <p className="lead">
        The last 200 runs, with their logs. The audit log records what was done to VMs from the VMs page (pinned
        host keys, check runs, real runs and their results), with the session and address it came from.
      </p>
      {!data ? <Loading error={error} /> : data.runs.length ? (
        <RunsTable runs={data.runs} caption={`The last ${data.runs.length} runs, newest first`} />
      ) : <p>No runs yet. <Link href="/run">Start one</Link>.</p>}
    </>
  );
}

function useNow(running: boolean): number {
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(timer);
  }, [running]);
  return now;
}

// After a VMs page check run that passed: the same plan for real, within 30 minutes, once, after a confirmation.
// For the updates playbook the confirmation names the VMs that may reboot.
function ApplyPart({ run, apply }: { run: Run; apply: ApplyInfo }) {
  if (run.kind === "kubernetes") return <K8sApplyPart run={run} apply={apply} />;
  return <VmApplyPart run={run} apply={apply} />;
}

function k8sSummary(run: Run): string {
  const target = (run.targets?.[0] ?? {}) as unknown as K8sTarget;
  return `${target.cluster ?? "?"}, ${target.action ?? "?"}${target.version ? ` (k3s ${target.version})` : ""}`;
}

// After a Kubernetes check run that passed: the same cluster and tag for real, within 30 minutes, once. An upgrade's
// confirmation is its version, typed again.
function K8sApplyPart({ run, apply }: { run: Run; apply: ApplyInfo }) {
  const { navigate } = useRouter();
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const target = (run.targets?.[0] ?? {}) as unknown as K8sTarget;
  const upgrade = target.action === "upgrade";
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    const reply = await post<{ redirect?: string; error?: string }>("/api/kubernetes/apply",
      formData(event.currentTarget));
    setBusy(false);
    if (reply.ok && reply.data.redirect) navigate(reply.data.redirect);
    else setError(reply.data.error ?? `The server answered ${reply.status}.`);
  };
  return (
    <section className="card" aria-labelledby="apply-heading">
      <div className="card-body">
        <h2 id="apply-heading">Run it for real</h2>
        {apply.possible ? (
          <form noValidate onSubmit={submit} className="stack">
            <ErrorMessage message={error} id="apply-error" />
            <input type="hidden" name="run_id" value={run.id} />
            <p>
              The same run without check mode: {upgrade ? "upgrade" : "install"} cluster <code>{target.cluster}</code>
              {" "}({plural(target.members?.length ?? 0, "member", "members")}: {(target.members ?? []).join(", ")})
              {upgrade ? <>, one node at a time, to k3s <code>{target.version}</code></> : null}
              {apply.until ? <>; possible until <time dateTime={isoTime(apply.until)}>{when(apply.until)}</time></> : null}.
            </p>
            {upgrade ? (
              <div className="field">
                <label htmlFor="apply-version">Type the version to confirm the upgrade</label>
                <input type="text" id="apply-version" name="confirm_version" className="mono" autoComplete="off"
                       spellCheck={false} aria-describedby="apply-version-help" />
                <p className="help" id="apply-version-help">
                  <code>{target.version}</code>: each node is drained, upgraded and uncordoned before the next.
                </p>
              </div>
            ) : null}
            <div className="check">
              <input type="checkbox" id="apply-confirm" name="confirm" checked={confirm}
                     onChange={(e) => setConfirm(e.target.checked)} />
              <label htmlFor="apply-confirm">
                {upgrade ? `I have read what would change, and want to upgrade ${target.cluster} to ${target.version} now`
                  : `I have read what would change, and want to install k3s on ${target.cluster}'s members now`}
              </label>
            </div>
            <div className="actions">
              <button type="submit" className="button danger" aria-disabled={busy || undefined}>
                <Icon name="play" />{upgrade ? "Upgrade the cluster for real" : "Install for real"}
              </button>
            </div>
          </form>
        ) : (
          <p>{apply.problem} <Link href="/run">Open the Run page</Link></p>
        )}
      </div>
    </section>
  );
}

function VmApplyPart({ run, apply }: { run: Run; apply: ApplyInfo }) {
  const { navigate } = useRouter();
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const hosts = run.targets ?? [];
  const updates = run.kind === "updates";
  const reboots = updates && run.options?.updates_reboot === "if_required";
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    const reply = await post<{ redirect?: string; error?: string }>("/api/vms/apply",
      confirm ? { run_id: run.id, confirm: "on" } : { run_id: run.id });
    setBusy(false);
    if (reply.ok && reply.data.redirect) navigate(reply.data.redirect);
    else setError(reply.data.error ?? `The server answered ${reply.status}.`);
  };
  return (
    <section className="card" aria-labelledby="apply-heading">
      <div className="card-body">
        <h2 id="apply-heading">Run it for real</h2>
        {apply.possible ? (
          <form noValidate onSubmit={submit} className="stack">
            <ErrorMessage message={error} id="apply-error" />
            {updates ? (
              <p>
                The same plan without check mode: the same {plural(hosts.length, "VM", "VMs")}, choices and pinned
                host keys. It installs what the results above list, a wave at a time
                {apply.until ? <>; possible until <time dateTime={isoTime(apply.until)}>{when(apply.until)}</time></> : null}.
              </p>
            ) : (
              <p>
                The same plan without check mode: the same {plural(hosts.length, "VM", "VMs")}, settings, parts and
                pinned host keys. It changes them as the results above say
                {apply.until ? <>; possible until <time dateTime={isoTime(apply.until)}>{when(apply.until)}</time></> : null}.
              </p>
            )}
            <ul className="plain-list">
              {hosts.map((t) => <li key={t.vmid}><code>{t.name}</code> (VM {t.vmid}{t.address ? `, ${t.address}` : ""})</li>)}
            </ul>
            {updates ? (
              reboots ? (
                <Notice notice={{ kind: "warning", message: `These VMs may reboot, inside their reboot window, if an update asks for it: ${
                  hosts.map((t) => t.name).join(", ")}.` }} />
              ) : <p>Nothing reboots (reboots: never).</p>
            ) : null}
            <div className="check">
              <input type="checkbox" id="apply-confirm" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
              <label htmlFor="apply-confirm">
                {updates
                  ? `I have read what would be installed, and want to update ${hosts.length === 1 ? "this VM" : `these ${hosts.length} VMs`} now${reboots ? `, rebooting ${hosts.length === 1 ? "it" : "them"} if needed` : ""}`
                  : `I have read what would change, and want to change ${hosts.length === 1 ? "this VM" : `these ${hosts.length} VMs`} now`}
              </label>
            </div>
            <div className="actions">
              <button type="submit" className="button danger" aria-disabled={busy || undefined}>
                <Icon name="play" />{updates ? "Install the updates for real" : "Run the baseline for real"}
              </button>
            </div>
          </form>
        ) : (
          <p>{apply.problem} <Link href="/vms">Open the VMs page</Link></p>
        )}
      </div>
    </section>
  );
}

export function RunDetail({ id }: { id: string }) {
  const page = useData<RunDetailData>(`/api/runs/${encodeURIComponent(id)}`);
  const { navigate } = useRouter();
  const [ended, setEnded] = useState<string | null>(null);
  const [notice, setNotice] = useState<NoticeT | null>(null);
  const { data, reload } = page;
  const run = data?.run;
  const running = !!run && !run.done && !ended;
  const now = useNow(running);
  const onEnd = useCallback((status: string) => {
    setEnded(status);
    reload();
  }, [reload]);

  useEffect(() => {
    if (page.error && /no such run/i.test(page.error)) navigate("/runs");
  }, [page.error, navigate]);

  const stop = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const reply = await post<{ message?: string; kind?: NoticeT["kind"] }>(
      `/api/runs/${encodeURIComponent(id)}/stop`, {});
    if (reply.data.message) setNotice({ kind: reply.data.kind ?? "ok", message: reply.data.message });
  };

  if (!data || !run) return <><PageHead title="Run" /><Loading error={page.error} /></>;
  const status = run.done ? run.status : ended ?? run.status;
  return (
    <>
      <PageHead title={`${run.action}${run.check ? " (check mode)" : ""}`} crumb={<>History · run {run.id}</>}
                badge={<span id="run-status" aria-live="polite"><StatusBadge status={status} returncode={run.returncode} /></span>}
                actions={
                  <>
                    <a className="button secondary" href={`/runs/${run.id}/log`} download>
                      <Icon name="download" />Download the log
                    </a>
                    {running ? (
                      <form method="post" action={`/api/runs/${run.id}/stop`} onSubmit={stop}>
                        <button type="submit" className="button danger"><Icon name="stop" />Stop the run</button>
                      </form>
                    ) : null}
                  </>
                } />
      {notice ? <Notice notice={notice} /> : null}
      <dl className="meta">
        <div><dt>Started</dt><dd><time dateTime={isoTime(run.started)}>{when(run.started)}</time></dd></div>
        <div><dt>{running ? "Elapsed" : "Duration"}</dt><dd>{duration(run, now)}</dd></div>
        <div><dt>Options</dt><dd>{runOptions(run)}</dd></div>
        {run.playbook ? <div><dt>Playbook</dt><dd>{run.playbook}</dd></div> : null}
        {run.kind === "vms" || run.kind === "updates" ? (
          <div><dt>Started from</dt><dd>The VMs page{run.kind === "updates" ? " (updates)" : ""}</dd></div>
        ) : null}
        {run.kind === "kubernetes" ? (
          <div><dt>Cluster</dt><dd>{k8sSummary(run)}</dd></div>
        ) : null}
        {run.applied_from ? (
          <div><dt>Checked by</dt><dd><Link href={`/runs/${run.applied_from}`}>check run {run.applied_from}</Link></dd></div>
        ) : null}
      </dl>
      {data.apply && !running ? <ApplyPart run={run} apply={data.apply} /> : null}
      {data.apply?.possible && !running && run.kind === "updates" ? <ScheduleForm run={run} /> : null}
      {run.kind === "vms" || run.kind === "updates" || data.hosts ? (
        <HostResults runId={run.id} initial={data.hosts ?? null}
                     targets={run.kind === "kubernetes" ? [] : run.targets ?? []} running={running}
                     check={run.check} />
      ) : null}
      <LogView key={run.id} initial={data.log}
               stream={!run.done ? `/runs/${encodeURIComponent(run.id)}/stream?offset=${data.offset}` : null}
               onEnd={onEnd} />
    </>
  );
}
