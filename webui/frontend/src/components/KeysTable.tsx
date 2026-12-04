// The SSH keys a run installs for the admin user (the Defaults page after a Save or a preview, and the Run page):
// each key's type, fingerprint and comment, in a table titled by where they come from.

import type { KeySetInfo, KeySource } from "../types";
import { Notice } from "./Parts";

function list(items: string[]): string {
  if (items.length < 2) return items.join("");
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

export function sourceName(source: KeySource, keys: KeySetInfo): string {
  switch (source) {
    case "github": return `${keys.github_user}'s GitHub account`;
    case "url": return "the keys URL";
    case "ui": return "the web UI's own key";
    default: return "the extra keys";
  }
}

// "From octocat's GitHub account, the extra keys and the web UI's own key".
export function keysTitle(keys: KeySetInfo): string {
  return `From ${list(keys.sources.map((s) => sourceName(s, keys)))}`;
}

// What to say about a set of keys beside (or instead of) the table: nothing, a warning or an error.
export function keysProblem(keys: KeySetInfo): string {
  if (keys.error) return `The keys couldn't be shown: ${keys.error}`;
  if (!keys.keys.length && keys.templated?.length) return ""; // TemplatedKeys says what is installed
  if (!keys.keys.length) {
    return keys.github_user
      ? `${keys.github_user} has no public keys on GitHub and there are no extra keys: the playbooks would refuse to run.`
      : "No keys: enter a GitHub user or extra keys. The playbooks would refuse to run.";
  }
  if (keys.github_user && keys.downloaded === 0) {
    return `${keys.github_user} has no public keys on GitHub: only the extra keys, or the web UI's own key, would be installed.`;
  }
  return "";
}

// Keys set by hand in the inventory as a template: the playbooks fill it in and install what it gives, which the
// web UI can't read. Shown as written, never left out.
export function TemplatedKeys({ keys }: { keys: KeySetInfo }) {
  if (!keys.templated?.length) return null;
  return (
    <Notice notice={{ kind: "warning", message: `The extra keys are set by hand in the inventory as ${
      keys.templated.length === 1 ? "a template" : "templates"}: the playbooks fill ${
      keys.templated.length === 1 ? "it" : "them"} in and install those keys too, which the web UI can't show.` }}>
      <ul>
        {keys.templated.map((t) => <li key={t}><code>{t}</code></li>)}
      </ul>
    </Notice>
  );
}

export function KeysTable({ keys, id }: { keys: KeySetInfo; id: string }) {
  const several = keys.sources.length > 1;
  return (
    <div className="table-wrap card" tabIndex={0} role="region" aria-labelledby={`${id}-caption`}>
      <table>
        <caption id={`${id}-caption`}>{keysTitle(keys)} (what the servers will accept)</caption>
        <thead>
          <tr>
            <th scope="col">Type</th>
            <th scope="col">Fingerprint</th>
            <th scope="col">Comment</th>
            {several ? <th scope="col">From</th> : null}
          </tr>
        </thead>
        <tbody>
          {keys.keys.map((k) => (
            <tr key={k.fingerprint}>
              <td>{k.type}</td>
              <td><code className="fp">{k.fingerprint}</code></td>
              <td>{k.comment}</td>
              {several ? <td>{sourceName(k.source, keys)}</td> : null}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
