// A form field drawn from the server's description of it (schema.py): its label, help, default and variable
// name, the value saved, and the server's error for it. Inputs are uncontrolled: what the user types stays in
// the form until a save succeeds and the page loads the saved values again.
//
// A value set by hand in the inventory that a field can't show as it is comes with a note (main.py value_note),
// and the server keeps it as written while the field is sent as shown: a switch is a choice of three whose first,
// AS_WRITTEN, keeps it; a drop-down gets the value as an extra first choice; a set of choices an extra ticked box.

import type { ReactNode } from "react";
import type { Cluster, FieldMeta, Note, Values } from "../types";
import { Icon } from "./Icons";

// The first choice of a switch set by hand as anything but true or false: keep it as written. A set of choices
// sends it for its extra box, so the server tells it from the same choices ticked one by one.
export const AS_WRITTEN = "as-written";

// Beside each switch's tick box and each set of choices (main.py unchanged, clusters.parse): the form had the boxes,
// so a box left out was unticked. A form without it (an API client's) leaves the setting as it was.
export function Shown({ name }: { name: string }) {
  return <input type="hidden" name={`${name}__shown`} value="1" />;
}

export function fieldId(name: string): string {
  return `f-${name}`;
}

export function FieldError({ id, error }: { id: string; error?: string }) {
  if (!error) return null;
  return (
    <p className="error" id={`${id}-error`}>
      <Icon name="alert" />
      <span><span className="visually-hidden">Error: </span>{error}</span>
    </p>
  );
}

function Help({ field, id, children }: { field: FieldMeta; id: string; children?: ReactNode }) {
  return (
    <p className="help" id={`${id}-help`}>
      {children ?? (field.help ? `${field.help} ` : null)}
      <span>
        Variable <code>{field.variable}</code>
        {field.default !== null ? <>, default <code>{field.default}</code></> : null}.
      </span>
    </p>
  );
}

function describedBy(id: string, error?: string, extra: string[] = [], note?: Note): string {
  return [`${id}-help`, ...(note ? [`${id}-note`] : []), ...(error ? [`${id}-error`] : []), ...extra].join(" ");
}

// What the page keeps as written, under the field.
export function FieldNote({ id, note }: { id: string; note?: Note }) {
  return note ? <p className="note" id={`${id}-note`}>{note.message}</p> : null;
}

// A switch set by hand as something other than on or off: kept as written, or On or Off.
export function SwitchChoice({ id, name, note, describedBy, invalid }: {
  id: string;
  name: string;
  note?: Note;
  describedBy: string;
  invalid?: boolean;
}) {
  return (
    <div className="select">
      <select id={id} name={name} defaultValue={AS_WRITTEN} aria-describedby={describedBy} aria-invalid={invalid}>
        <option value={AS_WRITTEN}>As written: {note?.written ?? ""}{note?.reading ? ` (${note.reading})` : ""}</option>
        <option value="true">On</option>
        <option value="false">Off</option>
      </select>
    </div>
  );
}

function Required({ field }: { field: FieldMeta }) {
  return field.required && !field.saved ? <span className="req"> (required)</span> : null;
}

const WIDE = new Set(["list", "multiline"]);

export function Field({ field, values, error, list, prefix = "", note }: {
  field: FieldMeta;
  values: Values;
  error?: string;
  list?: string; // the id of a <datalist> of suggestions
  prefix?: string; // before the name, for a form with several of the same fields (clusters-0-)
  note?: Note; // a value set by hand that the field keeps as written
}) {
  const name = prefix + field.name;
  const id = fieldId(name);
  const value = values[field.name];
  const invalid = error ? true : undefined;

  if (field.kind === "bool" && value === AS_WRITTEN) {
    return (
      <div className="field">
        <label htmlFor={id}>{field.label}</label>
        <SwitchChoice id={id} name={name} note={note} describedBy={describedBy(id, error, [], note)} invalid={invalid} />
        <Help field={field} id={id} />
        <FieldNote id={id} note={note} />
        <FieldError id={id} error={error} />
      </div>
    );
  }

  if (field.kind === "bool") {
    return (
      <div className="check-field">
        <div className="check">
          <input type="checkbox" id={id} name={name} defaultChecked={value === true}
                 aria-describedby={describedBy(id, error)} aria-invalid={invalid} />
          <label htmlFor={id}>{field.label}</label>
          <Shown name={name} />
        </div>
        <Help field={field} id={id} />
        <FieldError id={id} error={error} />
      </div>
    );
  }

  if (field.kind === "list" && field.choices) {
    // A set of the choices: one checkbox each, in a group named by the label. A value set by hand that isn't a set
    // of them is one more box, ticked: sent as shown, it is kept as written.
    const written = note?.kind === "choice" ? note.written ?? "" : null;
    const chosen = written === null ? String(value ?? "").split("\n") : [];
    return (
      <fieldset className="field wide check-group" id={id} tabIndex={-1}
                aria-describedby={describedBy(id, error, [], note)}>
        <legend>{field.label}</legend>
        <Shown name={name} />
        <div className="check-row">
          {written !== null ? (
            <div className="check">
              <input type="checkbox" id={`${id}-as-written`} name={name} value={AS_WRITTEN} defaultChecked />
              <label htmlFor={`${id}-as-written`}>As written: <code>{written}</code></label>
            </div>
          ) : null}
          {field.choices.map((choice) => (
            <div className="check" key={choice}>
              <input type="checkbox" id={`${id}-${choice}`} name={name} value={choice}
                     defaultChecked={chosen.includes(choice)} />
              <label htmlFor={`${id}-${choice}`}>{field.choice_labels?.[choice] ?? choice}</label>
            </div>
          ))}
        </div>
        <Help field={field} id={id} />
        <FieldNote id={id} note={note} />
        <FieldError id={id} error={error} />
      </fieldset>
    );
  }

  let control: ReactNode;
  const described = describedBy(id, error, [], note);
  if (field.kind === "choice") {
    const written = note?.kind === "choice" && !(field.choices ?? []).includes(String(value ?? ""));
    control = (
      <div className="select">
        <select id={id} name={name} defaultValue={String(value ?? "")} aria-describedby={described}
                aria-invalid={invalid}>
          {written ? <option value={String(value ?? "")}>As written: {String(value ?? "")}</option> : null}
          {(field.choices ?? []).map((choice) => (
            <option key={choice} value={choice}>{field.choice_labels?.[choice] ?? choice}</option>
          ))}
        </select>
      </div>
    );
  } else if (field.kind === "list" || field.kind === "multiline") {
    const rows = field.kind === "multiline" ? 6 : field.name === "admin_extra_ssh_keys" || field.name === "firewall_allow" ? 4 : 3;
    control = (
      <textarea id={id} name={name} rows={rows} spellCheck={false} defaultValue={String(value ?? "")}
                aria-describedby={described} aria-invalid={invalid} />
    );
  } else if (field.kind === "secret") {
    control = (
      <>
        <input type="password" id={id} name={name} autoComplete="new-password" spellCheck={false}
               aria-describedby={describedBy(id, error, [`${id}-saved`])} aria-invalid={invalid} />
        <p className="saved" id={`${id}-saved`}>
          {field.saved ? "A value is saved. Leave this empty to keep it." : "Not set yet."}
        </p>
        {field.saved && !field.required ? (
          <div className="check">
            <input type="checkbox" id={`${id}-clear`} name={`${name}__clear`} />
            <label htmlFor={`${id}-clear`}>Remove the saved value</label>
          </div>
        ) : null}
      </>
    );
  } else {
    control = (
      <input type="text" id={id} name={name} defaultValue={String(value ?? "")} className="mono"
             inputMode={field.kind === "int" ? "numeric" : undefined} list={list} spellCheck={false}
             autoComplete="off" aria-describedby={described} aria-invalid={invalid} />
    );
  }
  return (
    <div className={`field${WIDE.has(field.kind) ? " wide" : ""}`}>
      <label htmlFor={id}>{field.label}<Required field={field} /></label>
      {control}
      <Help field={field} id={id} />
      <FieldNote id={id} note={note} />
      <FieldError id={id} error={error} />
    </div>
  );
}

// The Proxmox node as a dropdown of the cluster's nodes from the last connection test.
export function NodeField({ field, values, error, cluster, note }: {
  field: FieldMeta;
  values: Values;
  error?: string;
  cluster: Cluster;
  note?: Note;
}) {
  const id = fieldId(field.name);
  const value = String(values[field.name] ?? "");
  const nodes = cluster.nodes ?? {};
  return (
    <div className="field">
      <label htmlFor={id}>{field.label} <span className="req">(required)</span></label>
      <div className="select">
        <select id={id} name={field.name} defaultValue={value} aria-describedby={describedBy(id, error, [], note)}
                aria-invalid={error ? true : undefined}>
          {!value ? <option value="" disabled>Choose a node</option> : null}
          {value && !(value in nodes) ? <option value={value}>{value} (not in the cluster)</option> : null}
          {Object.keys(nodes).sort().map((name) => (
            <option key={name} value={name}>{name} ({nodes[name]})</option>
          ))}
        </select>
      </div>
      <Help field={field} id={id}>
        {cluster.name ? <>The nodes of cluster <strong>{cluster.name}</strong></> : "The nodes the API reports"},
        from the last connection test; test again to refresh the list. {field.help}{" "}
      </Help>
      <FieldNote id={id} note={note} />
      <FieldError id={id} error={error} />
    </div>
  );
}

// The ISO storage as a dropdown of the storages that allow ISO images, from the last connection test.
export function IsoStorageField({ field, values, error, cluster, note }: {
  field: FieldMeta;
  values: Values;
  error?: string;
  cluster: Cluster;
  note?: Note;
}) {
  const id = fieldId(field.name);
  const value = String(values[field.name] ?? "");
  const storages = cluster.iso_storages ?? {};
  const imports = cluster.import_storages;
  return (
    <div className="field">
      <label htmlFor={id}>{field.label}</label>
      <div className="select">
        <select id={id} name={field.name} defaultValue={value} aria-describedby={describedBy(id, error, [], note)}
                aria-invalid={error ? true : undefined}>
          {/* Set by hand as empty: kept as written, not the first storage. */}
          {!value ? <option value="">As written: (empty)</option> : null}
          {value && !(value in storages) ? <option value={value}>{value} (doesn't allow ISO images)</option> : null}
          {Object.keys(storages).sort().map((name) => (
            <option key={name} value={name}>
              {name} ({storages[name]}{imports?.includes(name) ? ", Import" : ""})
            </option>
          ))}
        </select>
      </div>
      <Help field={field} id={id}>
        The storages that allow ISO images, from the last connection test{imports
          ? "; Import marks those that allow Import content too, which cloud images need" : ""}. {field.help}{" "}
      </Help>
      <FieldNote id={id} note={note} />
      <FieldError id={id} error={error} />
    </div>
  );
}
