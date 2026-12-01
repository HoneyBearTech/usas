// The VMs page: the cluster's VMs and containers, with their addresses and whether the playbooks support them,
// and the baseline or updates run against the ones selected (VmRun). It asks the server again every 30 seconds while the tab
// is visible (sooner while guest agents are still answering, later after an error), and a refresh never
// reorders the rows, moves the focus or drops the selection: a new order comes only from the sort buttons.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { ChangeEvent } from "react";
import { get } from "../api";
import { Icon } from "../components/Icons";
import type { IconName } from "../components/Icons";
import { Loading, Notice, PageHead } from "../components/Parts";
import { errorText } from "../data";
import { plural } from "../format";
import { Link } from "../router";
import type { IpSource, Vm, VmSupport, VmsData } from "../types";
import { VmRun } from "./VmRun";

export const POLL_MS = 30_000;
export const FILL_MS = 5_000; // while guest agents are still answering
export const BACKOFF_MS = 120_000; // after an error

export type SortKey = "name" | "vmid" | "node" | "status" | "cpu" | "mem" | "ip" | "support";
export interface Sort {
  key: SortKey;
  ascending: boolean;
}

const COLUMNS: { key: SortKey; label: string }[] = [
  { key: "name", label: "Name" },
  { key: "vmid", label: "VMID" },
  { key: "node", label: "Node" },
  { key: "status", label: "Status" },
  { key: "cpu", label: "CPU" },
  { key: "mem", label: "Memory" },
  { key: "ip", label: "Address" },
  { key: "support", label: "Playbooks" },
];

const SUPPORT: Record<VmSupport, { label: string; badge: string; rank: number }> = {
  supported: { label: "Supported", badge: "success", rank: 0 },
  override: { label: "Untested release", badge: "warning", rank: 1 },
  unknown: { label: "Confirm the OS", badge: "info", rank: 2 },
  unsupported: { label: "Not supported", badge: "error", rank: 3 },
};

export const SOURCES: Record<IpSource, string> = {
  agent: "guest agent",
  inventory: "inventory",
  ipconfig0: "cloud-init settings",
};

const STATUS_ICONS: Record<string, IconName> = { running: "play", stopped: "stop", paused: "pause" };

// Why there is no guest-agent data, in words.
const AGENT_STATES: Record<string, string> = {
  pending: "Asking the guest agent…",
  off: "No guest agent configured",
  "not-running": "Guest agent not running",
  forbidden: "The token may not ask the guest agent",
  timeout: "Guest agent didn't answer in time",
  error: "Guest agent error",
  unknown: "Couldn't read the VM's config",
};

export function statusLabel(status: string): string {
  return status ? status[0].toUpperCase() + status.slice(1) : "Unknown";
}

export function bytes(n: number): string {
  const gib = n / 1024 ** 3;
  if (gib >= 1) return `${gib >= 10 ? Math.round(gib) : Math.round(gib * 10) / 10} GiB`;
  return `${Math.round(n / 1024 ** 2)} MiB`;
}

function ipKey(ip: string): number {
  if (!ip) return Number.POSITIVE_INFINITY;
  return ip.split(".").reduce((sum, part) => sum * 256 + Number(part), 0);
}

function sortValue(vm: Vm, key: SortKey): number | string {
  switch (key) {
    case "vmid": return vm.vmid;
    case "cpu": return vm.status === "running" ? vm.cpu : -1;
    case "mem": return vm.maxmem && vm.status === "running" ? vm.mem / vm.maxmem : -1;
    case "ip": return ipKey(vm.ip);
    case "support": return SUPPORT[vm.support]?.rank ?? 9;
    default: return String(vm[key]).toLowerCase();
  }
}

export function compareVms(a: Vm, b: Vm, sort: Sort): number {
  const x = sortValue(a, sort.key);
  const y = sortValue(b, sort.key);
  const order = typeof x === "number" && typeof y === "number" ? x - y
    : String(x).localeCompare(String(y), undefined, { numeric: true });
  return (sort.ascending ? order : -order) || a.vmid - b.vmid;
}

// The rows' order after a refresh: the VMs already shown keep their places, new ones go at the end in the
// current sort order, and VMs that are gone drop out.
export function arrange(previous: number[], vms: Vm[], sort: Sort): number[] {
  const present = new Set(vms.map((vm) => vm.vmid));
  const kept = previous.filter((id) => present.has(id));
  const known = new Set(kept);
  const added = vms.filter((vm) => !known.has(vm.vmid)).sort((a, b) => compareVms(a, b, sort)).map((vm) => vm.vmid);
  return [...kept, ...added];
}

interface Filters {
  text: string;
  node: string;
  status: string;
  support: string;
  cluster: string; // a Kubernetes cluster's name, NO_CLUSTER, or "" for any
}

export const NO_CLUSTER = "-";

export function matches(vm: Vm, filters: Filters): boolean {
  const text = filters.text.trim().toLowerCase();
  if (text) {
    const haystack = [vm.name, String(vm.vmid), vm.ip, ...vm.addresses, vm.os, vm.inventory_name, ...vm.tags]
      .join(" ").toLowerCase();
    if (!text.split(/\s+/).every((word) => haystack.includes(word))) return false;
  }
  if (filters.node && vm.node !== filters.node) return false;
  if (filters.status && (filters.status === "other" ? ["running", "stopped"].includes(vm.status) : vm.status !== filters.status)) {
    return false;
  }
  if (filters.cluster && (vm.k8s?.cluster ?? NO_CLUSTER) !== filters.cluster) return false;
  return !filters.support || vm.support === filters.support;
}

// A Kubernetes member's line in the name cell: its role and cluster (from the inventory, or only its Proxmox tag),
// and whether a fleet update drains it first.
function K8sMember({ vm }: { vm: Vm }) {
  const k8s = vm.k8s;
  if (!k8s) return null;
  return (
    <>
      <span className="sub">
        Kubernetes: {k8s.role} of <strong>{k8s.cluster}</strong>
        {k8s.inventory ? "" : " (Proxmox tag only, not in the inventory)"}
      </span>
      {!k8s.drain ? <span className="sub warning-text">Updates don't drain it first</span> : null}
    </>
  );
}

interface Poll {
  data: VmsData | null;
  error: string | null;
  setup: string | null;
  busy: boolean;
  refresh: () => void;
}

// Loads /api/vms now and then again: every POLL_MS, FILL_MS while agents are still answering, BACKOFF_MS
// after an error, and not at all while the tab is hidden (it catches up when the tab shows again).
function useVms(): Poll {
  const [state, setState] = useState<{ data: VmsData | null; error: string | null; setup: string | null }>(
    { data: null, error: null, setup: null });
  const [busy, setBusy] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const loading = useRef(false);
  const last = useRef(0);
  const next = useRef(POLL_MS);
  const live = useRef(true);

  const schedule = useCallback((ms: number, run: () => void) => {
    clearTimeout(timer.current);
    next.current = ms;
    if (!document.hidden) timer.current = setTimeout(run, ms);
  }, []);

  const load = useCallback(async () => {
    if (loading.current) return;
    loading.current = true;
    setBusy(true);
    clearTimeout(timer.current);
    const reply = await get<VmsData & { error?: string; setup?: string }>("/api/vms");
    loading.current = false;
    if (!live.current) return;
    setBusy(false);
    last.current = Date.now();
    if (reply.ok) {
      setState({ data: reply.data, error: null, setup: null });
      schedule(reply.data.complete ? POLL_MS : FILL_MS, load);
    } else if (reply.status !== 401) {
      setState((s) => ({ ...s, error: errorText(reply.data, reply.status), setup: reply.data.setup ?? null }));
      schedule(BACKOFF_MS, load);
    }
  }, [schedule]);

  useEffect(() => {
    live.current = true;
    load();
    const onVisibility = () => {
      clearTimeout(timer.current);
      if (document.hidden) return;
      const due = next.current - (Date.now() - last.current);
      if (due <= 0) load();
      else timer.current = setTimeout(load, due);
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      live.current = false;
      clearTimeout(timer.current);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [load]);

  return { ...state, busy, refresh: load };
}

function Usage({ id, label, value, max, text }: { id: string; label: string; value: number; max: number; text: string }) {
  return (
    <span className="usage">
      {/* Grey up to 75 %, amber above it, red above 90 %: the number beside it says the same. */}
      <meter id={id} min={0} max={max} low={max * 0.75} high={max * 0.9} optimum={0} value={Math.min(value, max)}
             aria-label={label} />
      {/* Breaks only before "of", never inside an amount. */}
      <span className="usage-text">
        {text.split(" of ").map((part, i) => (
          <span key={part}>{i ? " " : null}<span className="nowrap">{i ? `of ${part}` : part}</span></span>
        ))}
      </span>
    </span>
  );
}

function VmRow({ vm, selected, onSelect }: { vm: Vm; selected: boolean; onSelect: (on: boolean) => void }) {
  const running = vm.status === "running";
  const label = vm.name || `VM ${vm.vmid}`;
  const why = `vm-why-${vm.vmid}`;
  const support = SUPPORT[vm.support] ?? SUPPORT.unknown;
  const kind = vm.type === "lxc" ? "container" : vm.template ? "template" : null;
  const others = vm.addresses.filter((a) => a !== vm.ip);
  const agentNote = AGENT_STATES[vm.agent];
  return (
    <tr className={selected ? "selected" : undefined}>
      <td data-label="Select" className="select-cell">
        <input type="checkbox" id={`vm-select-${vm.vmid}`} checked={selected && vm.selectable}
               disabled={!vm.selectable} onChange={(e) => onSelect(e.target.checked)}
               aria-label={`Select ${label}`} aria-describedby={vm.selectable ? undefined : why} />
      </td>
      <th scope="row" data-label="Name">
        <span className="vm-name">{vm.name || `VM ${vm.vmid}`}</span>
        {kind ? <span className="sub">{kind === "container" ? "Container (LXC)" : "Template"}</span> : null}
        {vm.inventory_name && vm.inventory_name !== vm.name ? (
          <span className="sub">Inventory: {vm.inventory_name}</span>
        ) : null}
        {vm.hostname && vm.hostname !== vm.name ? <span className="sub">Host name: {vm.hostname}</span> : null}
        <K8sMember vm={vm} />
        {vm.ours ? <span className="sub">Installed by USAS</span> : null}
        {vm.lock ? <span className="sub">Locked: {vm.lock}</span> : null}
      </th>
      <td data-label="VMID" className="mono">{vm.vmid}</td>
      <td data-label="Node" className="nowrap">{vm.node}</td>
      <td data-label="Status">
        <div className="cell">
          <span className={`vm-status vm-status-${STATUS_ICONS[vm.status] ? vm.status : "other"}`}>
            <Icon name={STATUS_ICONS[vm.status] ?? "alert"} />
            {statusLabel(vm.status)}
          </span>
          {running && agentNote ? <span className="sub">{agentNote}</span> : null}
        </div>
      </td>
      <td data-label="CPU">
        {running ? (
          <Usage id={`cpu-${vm.vmid}`} label={`CPU use of ${vm.name || vm.vmid}`} value={vm.cpu} max={1}
                 text={`${Math.round(vm.cpu * 100)} % of ${plural(vm.maxcpu, "vCPU", "vCPUs")}`} />
        ) : <span className="muted">—</span>}
      </td>
      <td data-label="Memory">
        {running && vm.maxmem ? (
          <Usage id={`mem-${vm.vmid}`} label={`Memory use of ${vm.name || vm.vmid}`} value={vm.mem} max={vm.maxmem}
                 text={`${bytes(vm.mem)} of ${bytes(vm.maxmem)}`} />
        ) : <span className="muted">—</span>}
      </td>
      <td data-label="Address">
        {vm.ip ? (
          <div className="cell">
            <span className="mono">{vm.ip}</span>
            <span className="sub">from the {vm.ip_source ? SOURCES[vm.ip_source] : "?"}</span>
            {others.length ? <span className="sub">Also {others.join(", ")}</span> : null}
          </div>
        ) : <span className="muted">Not known</span>}
      </td>
      <td data-label="Playbooks" className="reason">
        <div className="cell">
          <span className={`badge badge-${support.badge}`}>{support.label}</span>
          <span className="sub">{vm.reason}</span>
          {!vm.selectable && vm.why_not !== vm.reason ? (
            <span className="sub" id={why}>Can't be selected: {vm.why_not}</span>
          ) : null}
          {!vm.selectable && vm.why_not === vm.reason ? <span className="visually-hidden" id={why}>{vm.why_not}</span> : null}
          {vm.pinned.length ? <span className="sub">Host key pinned</span> : null}
        </div>
      </td>
    </tr>
  );
}

function SortButton({ column, sort, onSort }: { column: (typeof COLUMNS)[number]; sort: Sort; onSort: (key: SortKey) => void }) {
  const active = sort.key === column.key;
  return (
    <button type="button" className="sort" onClick={() => onSort(column.key)}>
      {column.label}
      <Icon name={active ? (sort.ascending ? "sort-up" : "sort-down") : "sort"} />
    </button>
  );
}

const NO_FILTERS: Filters = { text: "", node: "", status: "", support: "", cluster: "" };
const DEFAULT_SORT: Sort = { key: "vmid", ascending: true };

// The filters and the sort live in the page's address (?q=web&node=pve1&sort=-cpu), so a reload, the back
// button and a shared link keep them. Unknown values are ignored.
const PARAMS: [keyof Filters, string][] = [["text", "q"], ["node", "node"], ["status", "status"],
  ["support", "support"], ["cluster", "cluster"]];

export function viewFromSearch(search: string): { sort: Sort; filters: Filters } {
  const params = new URLSearchParams(search);
  const filters = { ...NO_FILTERS };
  for (const [field, param] of PARAMS) filters[field] = params.get(param) ?? "";
  const raw = params.get("sort") ?? "";
  const key = raw.replace(/^-/, "");
  const sort = COLUMNS.some((c) => c.key === key) ? { key: key as SortKey, ascending: !raw.startsWith("-") } : DEFAULT_SORT;
  return { sort, filters };
}

export function searchFromView(sort: Sort, filters: Filters): string {
  const params = new URLSearchParams();
  for (const [field, param] of PARAMS) if (filters[field]) params.set(param, filters[field]);
  if (sort.key !== DEFAULT_SORT.key || sort.ascending !== DEFAULT_SORT.ascending) {
    params.set("sort", `${sort.ascending ? "" : "-"}${sort.key}`);
  }
  const query = params.toString();
  return query ? `?${query}` : "";
}

export function Vms() {
  const { data, error, setup, busy, refresh } = useVms();
  const [initial] = useState(() => viewFromSearch(window.location.search));
  const [sort, setSort] = useState<Sort>(initial.sort);
  const [order, setOrder] = useState<number[]>([]);
  const [filters, setFilters] = useState<Filters>(initial.filters);
  // Replaces the address rather than adding to the history: typing in Find would otherwise fill the back button.
  useEffect(() => {
    const search = searchFromView(sort, filters);
    if (search !== window.location.search) {
      window.history.replaceState(window.history.state, "", window.location.pathname + search + window.location.hash);
    }
  }, [sort, filters]);
  const [selected, setSelected] = useState<number[]>([]);
  const selectAll = useRef<HTMLInputElement>(null);

  // A refresh keeps the rows where they are; a click on a sort button sorts them again.
  const arranged = useMemo(() => (data ? arrange(order, data.vms, sort) : []), [order, data, sort]);
  useEffect(() => {
    if (arranged.join() !== order.join()) setOrder(arranged);
  }, [arranged, order]);

  const onSort = (key: SortKey) => {
    const next = { key, ascending: sort.key === key ? !sort.ascending : true };
    setSort(next);
    if (data) setOrder([...data.vms].sort((a, b) => compareVms(a, b, next)).map((vm) => vm.vmid));
  };

  const byId = useMemo(() => new Map((data?.vms ?? []).map((vm) => [vm.vmid, vm])), [data]);
  const rows = arranged.map((id) => byId.get(id)).filter((vm): vm is Vm => !!vm);
  const shown = rows.filter((vm) => matches(vm, filters));
  const nodes = [...new Set((data?.vms ?? []).map((vm) => vm.node))].sort();
  const k8sClusters = [...new Set((data?.vms ?? []).flatMap((vm) => (vm.k8s ? [vm.k8s.cluster] : [])))].sort();
  const set = (name: keyof Filters) => (event: { target: { value: string } }) =>
    setFilters({ ...filters, [name]: event.target.value });
  const filtered = Object.values(filters).some(Boolean);
  const sortedBy = COLUMNS.find((c) => c.key === sort.key)?.label ?? "";

  // The selection survives refreshes and filters; VMs that can't be selected any more are left out of the run.
  const picked = selected.map((id) => byId.get(id)).filter((vm): vm is Vm => !!vm);
  const chosen = picked.filter((vm) => vm.selectable);
  const dropped = picked.filter((vm) => !vm.selectable);
  const shownSelectable = shown.filter((vm) => vm.selectable);
  const shownChosen = shownSelectable.filter((vm) => selected.includes(vm.vmid));
  const allShown = shownSelectable.length > 0 && shownChosen.length === shownSelectable.length;
  useEffect(() => {
    if (selectAll.current) selectAll.current.indeterminate = shownChosen.length > 0 && !allShown;
  });
  const select = (vmid: number) => (on: boolean) =>
    setSelected((now) => (on ? (now.includes(vmid) ? now : [...now, vmid]) : now.filter((id) => id !== vmid)));
  const goToRun = () => {
    const heading = document.getElementById("vm-run-heading");
    heading?.scrollIntoView({ block: "start" });
    heading?.focus({ preventScroll: true });
  };
  const onSelectAll = (event: ChangeEvent<HTMLInputElement>) => {
    const ids = shownSelectable.map((vm) => vm.vmid);
    setSelected((now) => (event.target.checked ? [...now, ...ids.filter((id) => !now.includes(id))]
      : now.filter((id) => !ids.includes(id))));
  };

  const actions = (
    <button type="button" className="button secondary" onClick={refresh} aria-disabled={busy || undefined}>
      <Icon name="refresh" />{busy ? "Refreshing…" : "Refresh"}
    </button>
  );
  const crumb = data ? `Playbooks · ${data.cluster ? `cluster ${data.cluster} · ` : ""}Proxmox VE ${data.version || "?"}` : "Playbooks";

  if (!data) {
    return (
      <>
        <PageHead title="VMs" crumb="Playbooks" actions={actions} />
        <Loading error={error} />
        {setup ? <p><Link href={setup}>Open the Proxmox page</Link></p> : null}
      </>
    );
  }
  return (
    <>
      <PageHead title="VMs" crumb={crumb} actions={actions} />
      <p className="lead">
        Every VM and container on the cluster, with the address the playbooks would use and whether they support
        it. The list refreshes every 30 seconds while this page is open. Select running VMs to run the
        baseline against them, or to install their updates: first a check run, which changes nothing.
      </p>
      {error ? <Notice notice={{ kind: "error", message: `The last refresh failed: ${error}` }} /> : null}
      {data.notes.map((note) => <Notice key={note.message} notice={note} />)}
      <form className="card filters" role="search" aria-label="Filter the VMs" onSubmit={(e) => e.preventDefault()}>
        <div className="card-body fields">
          <div className="field">
            <label htmlFor="vm-filter">Find</label>
            <input type="search" id="vm-filter" value={filters.text} onChange={set("text")} autoComplete="off"
                   spellCheck={false} aria-describedby="vm-filter-help" />
            <p className="help" id="vm-filter-help">Name, VMID, address, OS or tag</p>
          </div>
          <div className="field">
            <label htmlFor="vm-node">Node</label>
            <div className="select">
              <select id="vm-node" value={filters.node} onChange={set("node")}>
                <option value="">All nodes</option>
                {nodes.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
            </div>
          </div>
          <div className="field">
            <label htmlFor="vm-status">Status</label>
            <div className="select">
              <select id="vm-status" value={filters.status} onChange={set("status")}>
                <option value="">Any status</option>
                <option value="running">Running</option>
                <option value="stopped">Stopped</option>
                <option value="other">Other</option>
              </select>
            </div>
          </div>
          <div className="field">
            <label htmlFor="vm-support">Playbook support</label>
            <div className="select">
              <select id="vm-support" value={filters.support} onChange={set("support")}>
                <option value="">Any</option>
                {(Object.keys(SUPPORT) as VmSupport[]).map((k) => <option key={k} value={k}>{SUPPORT[k].label}</option>)}
              </select>
            </div>
          </div>
          {k8sClusters.length ? (
            <div className="field">
              <label htmlFor="vm-cluster">Kubernetes cluster</label>
              <div className="select">
                <select id="vm-cluster" value={filters.cluster} onChange={set("cluster")} aria-describedby="vm-cluster-help">
                  <option value="">Any</option>
                  {k8sClusters.map((c) => <option key={c} value={c}>{c}</option>)}
                  <option value={NO_CLUSTER}>Not in a cluster</option>
                </select>
              </div>
              <p className="help" id="vm-cluster-help">A cluster's members, from the inventory or their usas-k8s tags</p>
            </div>
          ) : null}
        </div>
        {filtered ? (
          <div className="card-foot">
            <button type="button" className="button secondary small" onClick={() => setFilters(NO_FILTERS)}>
              Clear the filters
            </button>
          </div>
        ) : null}
      </form>
      <p className="count" role="status" id="vm-count">
        {filtered ? `${shown.length} of ${plural(rows.length, "VM", "VMs")} shown` : plural(rows.length, "VM", "VMs")}
        {chosen.length ? `, ${chosen.length} selected` : ""}
      </p>
      {shownSelectable.length ? (
        <div className="check select-all">
          <input type="checkbox" id="vm-select-all" ref={selectAll} checked={allShown} onChange={onSelectAll} />
          <label htmlFor="vm-select-all">Select all VMs shown that can be selected</label>
        </div>
      ) : null}
      {rows.length === 0 ? <p>The cluster has no VMs or containers.</p> : (
        <div className="card table-wrap" tabIndex={0} role="region" aria-labelledby="vms-caption">
          <table className="stacked vms">
            <caption id="vms-caption">
              VMs and containers{data.cluster ? ` on cluster ${data.cluster}` : ""}
              <span className="visually-hidden">, sorted by {sortedBy}, {sort.ascending ? "ascending" : "descending"}</span>
            </caption>
            <thead>
              <tr>
                <th scope="col" className="select-cell"><span className="visually-hidden">Selected</span></th>
                {COLUMNS.map((column) => (
                  <th key={column.key} scope="col"
                      aria-sort={sort.key === column.key ? (sort.ascending ? "ascending" : "descending") : undefined}>
                    <SortButton column={column} sort={sort} onSort={onSort} />
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {shown.map((vm) => (
                <VmRow key={vm.vmid} vm={vm} selected={selected.includes(vm.vmid)} onSelect={select(vm.vmid)} />
              ))}
            </tbody>
          </table>
          {shown.length === 0 ? <p className="card-body">No VM matches the filters.</p> : null}
        </div>
      )}
      {chosen.length ? (
        // On a phone the run panel comes after every VM card: this bar stays at the bottom of the screen until
        // the panel is in view, and takes the user to it. Wider screens hide it (the table is short there).
        <div className="run-jump">
          <button type="button" className="button small" onClick={goToRun}>
            {plural(chosen.length, "VM", "VMs")} selected: go to the run
          </button>
        </div>
      ) : null}
      {picked.length ? (
        <VmRun vms={chosen} dropped={dropped} info={data.run} fetched={data.fetched} refresh={refresh} />
      ) : null}
    </>
  );
}
