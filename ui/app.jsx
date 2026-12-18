import {useEffect, useRef, useState} from "react";
import {createRoot} from "react-dom/client";

const token = location.hash.slice(1) || sessionStorage.getItem("hayz-token") || "";
if (location.hash) {
  sessionStorage.setItem("hayz-token", token);
  history.replaceState(null, "", location.pathname);
}
const views = ["Containers", "Resource comparison", "Templates", "Activity & alerts"];
const tabs = {console: "Terminal", processes: "Processes", files: "Files", isolation: "Isolation"};
const mib = 1048576;

async function api(action, body, query = {}) {
  const headers = {Authorization: "Bearer " + token};
  const options = {headers};
  if (body !== undefined) {
    options.method = "POST";
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch("/api/" + action + "?" + new URLSearchParams(query), options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "HAYZ request failed.");
  return result;
}

function alerts(container) {
  const result = [];
  if (container.running && container.memory >= container.ram * mib * 0.85)
    result.push("Memory above 85% of limit");
  if (container.oom_kills) result.push("Memory limit killed " + container.oom_kills + " process(es)");
  if (container.exit && container.exit !== 137) result.push("Runtime exited with status " + container.exit);
  return result;
}

function measurements(container, samples) {
  const rate = samples.get(container.name)?.rate;
  return [
    container.running && rate !== undefined ? rate.toFixed(1) + "%" : "—",
    container.running ? (container.memory / mib).toFixed(1) + " MiB" : "—",
    container.running ? Math.floor(container.uptime) + "s" : "—",
  ];
}

function Table({columns, rows, empty}) {
  if (!rows.length) return <p className="empty">{empty}</p>;
  return <div className="table-wrap"><table>
    <thead><tr>{columns.map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
    <tbody>{rows.map(([key, values]) => <tr key={key}>{values.map((value, index) =>
      <td key={columns[index]}>{value}</td>)}</tr>)}</tbody>
  </table></div>;
}

function Modal({id, onClose, children}) {
  const dialog = useRef(null);
  useEffect(() => { dialog.current.showModal(); }, []);
  return <dialog id={id} ref={dialog} aria-labelledby={id + "-title"} onCancel={onClose}>{children}</dialog>;
}

function Create({templates, initial, perform, close, error, busy}) {
  const [template, setTemplate] = useState(initial);
  function submit(event) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const name = data.get("name");
    perform("create", template ? {name, template} :
      {name, cpu: Number(data.get("cpu")), ram: Number(data.get("ram")), mode: data.get("mode"),
        priority: data.get("priority"), network: data.get("network")}, close);
  }
  return <Modal id="create" onClose={close}><form onSubmit={submit}>
    <h2 id="create-title">New container</h2>
    {error && <p role="alert" className="alert">{error}</p>}
    <label>Name<input name="name" required pattern={"[a-z][a-z0-9\\-]{0,39}"} placeholder="demo" /></label>
    <label>Template<select value={template} onChange={event => setTemplate(event.target.value)}>
      <option value="">Custom settings</option>
      {templates.map(item => <option key={item.name}>{item.name}</option>)}
    </select></label>
    <fieldset disabled={Boolean(template)}>
      <label>CPU (% of one core)<input name="cpu" type="number" min="1" max="6400" defaultValue="50" required /></label>
      <label>Memory (MiB)<input name="ram" type="number" min="8" max="1048576" defaultValue="128" required /></label>
      <label>Execution mode<select name="mode"><option value="">Host default</option><option>rootful</option><option>rootless</option></select></label>
      <label>CPU priority<select name="priority" defaultValue="normal"><option value="low">low (weight 25)</option><option value="normal">normal (weight 100)</option><option value="high">high (weight 400)</option></select></label>
      <label>Network<select name="network" defaultValue="isolated"><option value="isolated">isolated (loopback only)</option><option value="bridge">bridge (veth, rootful)</option></select></label>
    </fieldset>
    <div className="actions"><button type="button" onClick={close}>Cancel</button><button className="primary" disabled={busy}>Create</button></div>
  </form></Modal>;
}

function Detail({container, name, close, perform, error, busy}) {
  const [tab, setTab] = useState("console");
  const [path, setPath] = useState("/");
  const [result, setResult] = useState(null);
  const [readError, setReadError] = useState("");
  const [command, setCommand] = useState("");
  const output = useRef(null);
  const atBottom = useRef(true);
  useEffect(() => {
    let timer;
    let cancelled = false;
    async function read() {
      try {
        const data = await api(tab, undefined, {name, path});
        if (!cancelled) { setResult(data); setReadError(""); }
      } catch (failure) {
        if (!cancelled) setReadError(failure.message);
      } finally {
        if (!cancelled && tab !== "files") timer = setTimeout(read, 1000);
      }
    }
    read();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [name, tab, path]);
  useEffect(() => {
    if (output.current && atBottom.current) output.current.scrollTop = output.current.scrollHeight;
  }, [result]);
  function switchTo(next, directory = "/") {
    if (tab === next && path === directory) return;
    setResult(null);
    setReadError("");
    setTab(next);
    setPath(directory);
  }
  function send(event) {
    event.preventDefault();
    if (command) perform("input", {name, text: command + "\n"}, () => setCommand(""));
  }
  return <Modal id="detail" onClose={close}>
    <div className="dialog-head"><h2 id="detail-title">{name}</h2><button onClick={close}>Close</button></div>
    <div className="tabs" aria-label="Container details">{Object.entries(tabs).map(([key, title]) =>
      <button key={key} aria-pressed={tab === key} onClick={() => switchTo(key)}>{title}</button>)}</div>
    {(error || readError) && <p role="alert" className="alert">{error || readError}</p>}
    {tab === "console" && <>
      <pre className="terminal" ref={output} tabIndex={0} aria-label="Terminal output" onScroll={event => {
        const pane = event.currentTarget;
        atBottom.current = pane.scrollHeight - pane.scrollTop - pane.clientHeight < 25;
      }}>{result?.output.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g, "")}</pre>
      <form className="terminal-form" onSubmit={send}>
        <input aria-label="Shell command" autoComplete="off" value={command}
          placeholder={container?.running ? "Enter a shell command" : "Start the container to send commands"}
          onChange={event => setCommand(event.target.value)} disabled={!container?.running} />
        <button disabled={busy || !container?.running}>Send</button>
        <button type="button" disabled={busy || !container?.running}
          onClick={() => perform("input", {name, text: "\x03"})}>Ctrl+C</button>
      </form>
    </>}
    {tab === "isolation" && result && <>
      <h3>Namespaces · host vs {name}</h3>
      <Table columns={["Namespace", "Host", "Container", "Result"]} empty="No namespace data."
        rows={result.namespaces.map(item => [item.type, [item.type, item.host, item.container,
          <span className={item.isolated ? "badge running" : "badge"}>{item.isolated ? "Isolated" : "Shared"}</span>]])} />
      <h3>cgroup v2 files · {result.cgroup}</h3>
      <Table columns={["Kernel file", "Value"]} empty="No cgroup data."
        rows={Object.entries(result.files).map(([key, value]) => [key, [key, value]])} />
      {result.network && <p className="muted">Network: eth0 {result.network.container} ⇄ host {result.network.host_interface} {result.network.host}</p>}
    </>}
    {tab === "processes" && <Table columns={["PID", "Process", "State"]} empty={result ? "No running processes." : "Loading processes…"}
      rows={(result || []).map(item => [item.pid, [item.pid, item.name, item.state]])} />}
    {tab === "files" && <>
      <div className="breadcrumbs">{path} {path !== "/" &&
        <button onClick={() => switchTo("files", path.slice(0, path.lastIndexOf("/")) || "/")}>Up</button>}</div>
      <Table columns={["Name", "Type", "Size"]} empty={result ? "This directory is empty." : "Loading files…"}
        rows={(result || []).map(item => [item.name, [
          item.kind === "directory" ? <button onClick={() => switchTo("files", path.replace(/\/$/, "") + "/" + item.name)}>{item.name}</button> : item.name,
          item.kind, item.kind === "file" ? item.size + " B" : "—",
        ]])} />
    </>}
  </Modal>;
}

function App() {
  const [view, setView] = useState(views[0]);
  const [overview, setOverview] = useState(null);
  const [samples, setSamples] = useState(new Map());
  const [modal, setModal] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [connection, setConnection] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let timer;
    let cancelled = false;
    async function refresh() {
      try {
        const data = await api("overview");
        if (cancelled) return;
        const time = performance.now();
        setOverview(data);
        setConnection("");
        setSamples(previous => new Map(data.containers.filter(item => item.running).map(item => {
          const old = previous.get(item.name);
          if (old?.started === item.started && time - old.time < 150) return [item.name, old];
          const rate = old?.started === item.started ? Math.max(0, (item.cpu_usec - old.usage) / ((time - old.time) * 10)) : undefined;
          return [item.name, {time, started: item.started, usage: item.cpu_usec, rate}];
        })));
      } catch (failure) {
        if (!cancelled) setConnection(failure.message);
      } finally {
        if (!cancelled) timer = setTimeout(refresh, 1600);
      }
    }
    refresh();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [revision]);

  function open(next) { setError(""); setModal(next); }
  async function perform(action, data, success) {
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      await api(action, data);
      success?.();
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
      setRevision(previous => previous + 1);
    }
  }
  const {containers, templates, events} = overview || {containers: [], templates: [], events: []};
  const close = () => open(null);
  return <>
    <aside className="sidebar">
      <div className="brand"><span className="logo" aria-hidden="true"><i /></span><div>HAYZ <span lang="ar" dir="rtl">حَيِّز</span><small>Define Your Space.</small></div></div>
      <nav aria-label="Dashboard views">{views.map(title => <button key={title}
        aria-current={view === title ? "page" : undefined} onClick={() => { setError(""); setView(title); }}>{title}</button>)}</nav>
      <span className="course">Linux container runtime</span>
    </aside>
    <main>
      <header><h1 id="heading">{view}</h1><button className="primary" disabled={!overview}
        onClick={() => open({type: "create", template: ""})}>New container</button></header>
      {(connection || (!modal && error)) && <p id="notice" role="alert" className="alert">{connection || error}</p>}
      <section className="view" aria-labelledby="heading">
        {!overview && !connection && <p className="empty">Connecting to HAYZ…</p>}
        {overview && view === views[0] && (containers.length ? <div className="grid">{containers.map(item => {
          const {name, running} = item;
          return <article key={name} className="card">
            <div className="card-head"><h2>{name}</h2><span className={running ? "badge running" : "badge"}>{running ? "Running" : "Stopped"}</span></div>
            <p className="muted">{item.mode} · {item.cpu}% CPU · {item.ram} MiB limit · {item.priority} priority · {item.address ? "eth0 " + item.address : "loopback only"}</p>
            <div className="metrics">{measurements(item, samples).map((value, index) =>
              <span key={index}>{["CPU", "Memory", "Uptime"][index]}<strong>{value}</strong></span>)}</div>
            <div className="actions">
              <button disabled={busy} onClick={() => perform(running ? "stop" : "run", {name})}>{running ? "Stop" : "Run"}</button>
              <button disabled={busy} onClick={() => perform("restart", {name})}>Restart</button>
              <button onClick={() => open({type: "detail", name})}>Open</button>
              <button disabled={busy} onClick={() => {
                const template = prompt("Template name", name);
                if (template) perform("save_template", {name: template, source: name});
              }}>Save template</button>
              <button disabled={running || busy} onClick={() => {
                if (confirm("Delete " + name + " and its filesystem?")) perform("delete", {name});
              }}>Delete</button>
            </div>
            {alerts(item).map(message => <p key={message} className="alert">{message}</p>)}
          </article>;
        })}</div> : <p className="empty">No containers yet.</p>)}
        {overview && view === views[1] && <Table columns={["Container", "CPU (% of one core)", "Memory", "Uptime", "CPU limit", "RAM limit", "Priority (cpu.weight)", "Network"]}
          empty="Create a container to compare resources." rows={containers.map(item => [item.name,
            [item.name, ...measurements(item, samples), item.cpu + "%", item.ram + " MiB",
              item.priority + " (" + item.weight + ")", item.address || "loopback"]])} />}
        {overview && view === views[2] && <Table columns={["Template", "CPU limit", "RAM limit", "Mode", "Priority", "Network", "Use"]}
          empty="Save a template from a container to reuse its settings." rows={templates.map(item => [item.name,
            [item.name, item.cpu + "%", item.ram + " MiB", item.mode, item.priority || "normal", item.network || "isolated",
              <button onClick={() => open({type: "create", template: item.name})}>Use template</button>]])} />}
        {overview && view === views[3] && <>
          <Table columns={["Container", "Alert"]} empty="No resource alerts." rows={containers.flatMap(item =>
            alerts(item).map(message => [item.name + "/" + message, [item.name, message]]))} />
          <Table columns={["Time", "Container", "Event", "Details"]} empty="No activity recorded." rows={events.map((item, index) =>
            [item.time + "/" + index, [new Date(item.time * 1000).toLocaleString(), item.name, item.action, item.detail]])} />
        </>}
      </section>
    </main>
    {modal?.type === "create" && <Create templates={templates} initial={modal.template} {...{close, perform, error, busy}} />}
    {modal?.type === "detail" && <Detail name={modal.name} container={containers.find(item => item.name === modal.name)}
      {...{close, perform, error, busy}} />}
  </>;
}

createRoot(document.getElementById("app")).render(<App />);
