import { useCallback, useEffect, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { sessionFetch } from '../services/sessionFetch.js';
import { API_BASE, apiFetch } from '../services/api.js';
import './AdminModels.css';

const downloadKey = 'liara.modelDownloads';

function restoreDownloads() {
  try {
    const names = JSON.parse(sessionStorage.getItem(downloadKey));
    return Array.isArray(names) ? names.filter(name => typeof name === 'string') : [];
  } catch {
    return [];
  }
}

function bytes(value) {
  const scale = value >= 1e9 ? 1e9 : value >= 1e6 ? 1e6 : 1e3;
  const unit = scale === 1e9 ? 'GB' : scale === 1e6 ? 'MB' : 'kB';
  return (value / scale).toLocaleString('de-DE', { maximumFractionDigits: 1 }) + ' ' + unit;
}

function DownloadProgress({ name, data, onCancel }) {
  const [sending, setSending] = useState(false);
  const cancelling = sending || data.cancel_requested;
  const active = data.status === 'in_progress';
  const eta = data.eta_seconds;
  return (
    <div className="model-progress">
      <div role={data.status === 'failed' ? 'alert' : 'status'}>
        <strong>{name}</strong> · {active && cancelling ? 'Abbruch angefordert …' : data.message}
      </div>
      {active && <>
        <progress aria-label={'Download ' + name} max="100" value={data.total_bytes ? data.progress : undefined} />
        {data.total_bytes > 0 && <div className="model-metrics">
          <span>{data.progress} % · {bytes(data.completed_bytes)} von {bytes(data.total_bytes)}</span>
          <span>Geschwindigkeit {data.bytes_per_second ? bytes(data.bytes_per_second) + '/s' : '–'}</span>
          <span>Restzeit {eta == null ? '–' : 'ca. ' + (eta >= 60 ? Math.floor(eta / 60) + ' min ' : '') + eta % 60 + ' s'}</span>
        </div>}
        {data.job_id && !data.verifying && (
          <button className="model-danger" disabled={cancelling}
            aria-label={'Download abbrechen für ' + name}
            onClick={async () => {
              setSending(true);
              try { await onCancel(name, data.job_id); } finally { setSending(false); }
            }}>
            {cancelling ? 'Wird abgebrochen …' : 'Download abbrechen'}
          </button>
        )}
      </>}
    </div>
  );
}

export default function AdminModels() {
  const [params] = useSearchParams();
  const catalog = params.get('view') === 'download';
  const [inventory, setInventory] = useState(null);
  const [available, setAvailable] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [deleting, setDeleting] = useState('');
  const [pending, setPending] = useState('');
  const [requested, setRequested] = useState(restoreDownloads);
  const [statuses, setStatuses] = useState({});

  const load = useCallback(async (signal) => {
    setLoading(true);
    setError('');
    try {
      const storage = await apiFetch('/ollama/storage', { signal });
      if (!Array.isArray(storage.models)) throw new Error('Lokaler Modellbestand nicht verfügbar.');
      setInventory(storage);
      if (catalog) {
        const data = await apiFetch('/ollama/available', { signal });
        if (!Array.isArray(data.models)) throw new Error('Katalog nicht verfügbar.');
        setAvailable(data.models);
      }
    } catch (err) {
      if (!signal?.aborted) setError(err.message);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [catalog]);

  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal);
    return () => controller.abort();
  }, [load]);

  useEffect(() => {
    try {
      sessionStorage.setItem(downloadKey, JSON.stringify(requested));
    } catch { /* Polling also works without browser storage. */ }
    if (!requested.length) return;
    const controller = new AbortController();
    const { signal } = controller;
    const timers = new Map();
    async function poll(name) {
      let data;
      let delay = 250;
      try {
        const response = await sessionFetch(API_BASE + '/ollama/pull/status/' + encodeURIComponent(name),
          { signal, cache: 'no-store' });
        if (response.status === 404) {
          data = { status: 'failed', message: 'Downloadstatus abgelaufen. Bitte Bestand prüfen.' };
        } else if ([401, 403].includes(response.status)) {
          data = { status: 'failed', message: 'Anmeldung als Administrator erforderlich.' };
        } else {
          if (!response.ok) throw new Error();
          data = await response.json();
          if (data.cancel_requested) delay = 80;
        }
      } catch {
        data = { status: 'in_progress', message: 'Status nicht erreichbar. Neuer Versuch …' };
        delay = 3000;
      }
      if (signal.aborted) return;
      setStatuses(previous => ({ ...previous, [name]: data }));
      if (data.status === 'in_progress') {
        timers.set(name, setTimeout(() => poll(name), delay));
      } else {
        setRequested(previous => previous.filter(item => item !== name));
        if (['completed', 'cancelled', 'deleted'].includes(data.status)) load();
      }
    }
    requested.forEach(poll);
    return () => {
      controller.abort();
      timers.forEach(timer => clearTimeout(timer));
    };
  }, [requested, load]);

  async function cancelDownload(name, jobId) {
    setError('');
    try {
      const result = await apiFetch('/ollama/pull/' + encodeURIComponent(name) + '?job_id=' + encodeURIComponent(jobId),
        { method: 'DELETE', priority: 'high' });
      if (result.status === 'cancelled' && result.job_id === jobId) {
        setStatuses(previous => previous[name]?.job_id === jobId
          ? { ...previous, [name]: result } : previous);
        setRequested(previous => previous.filter(item => item !== name));
        load();
        return;
      }
      setRequested(previous => [...previous]);
      setStatuses(previous => previous[name]?.job_id === jobId && previous[name]?.status === 'in_progress'
        ? { ...previous, [name]: { ...previous[name], cancel_requested: true } } : previous);
    } catch (err) {
      setError(err.message);
    }
  }

  async function removeModel(model) {
    if (deleting || !window.confirm(model.name + ' (' + model.size + ') von LIARA löschen? ' +
      'Für die lokale Nutzung muss das Modell danach erneut installiert werden.')) return;
    setError('');
    setDeleting(model.name);
    try {
      await apiFetch('/ollama/model/' + encodeURIComponent(model.name), { method: 'DELETE' });
      setStatuses(previous => ({ ...previous, [model.name]: { status: 'deleted', message: 'Modell gelöscht.' } }));
      await load();
    } catch (err) {
      setError(err.message);
    } finally {
      setDeleting('');
    }
  }

  async function download(model) {
    if (pending || !window.confirm(`${model.name} auf LIARA herunterladen? Der Download benötigt etwa ${model.size} Speicherplatz.`)) return;
    setError('');
    setPending(model.name);
    try {
      const health = await apiFetch('/admin/health/full');
      const free = health.system?.resources?.disk?.free_gb;
      const size = Number.parseFloat(model.size);
      const scale = { MB: 1e6, GB: 1e9 }[model.size.split(' ')[1]];
      if (!Number.isFinite(free) || !Number.isFinite(size) || !scale) {
        throw new Error('Speicherbedarf konnte nicht geprüft werden.');
      }
      if (size * scale >= free * 1024 ** 3) {
        throw new Error(`Zu wenig Platz auf der Systempartition. Frei sind ${free} GiB.`);
      }
      const response = await sessionFetch(API_BASE + '/ollama/pull', {
        headers: { 'Content-Type': 'application/json' },
        method: 'POST',
        body: JSON.stringify({ model_name: model.name }),
      });
      if (!response.ok && response.status !== 409) {
        const reason = await response.json().catch(() => ({}));
        throw new Error(reason.detail || 'Download konnte nicht gestartet werden.');
      }
      const job = response.ok ? await response.json() : {};
      setStatuses(previous => ({ ...previous, [model.name]: {
        status: 'in_progress', job_id: job.job_id, message: 'Download wird vorbereitet …',
      } }));
      setRequested(previous => [...previous, model.name]);
    } catch (err) {
      setError(err.message);
    } finally {
      setPending('');
    }
  }

  const installed = new Set(inventory?.models.map(model => model.name));
  const models = catalog ? available : inventory?.models;

  return (
    <section className="admin-models">
      <h1>Ollama-Modelle</h1>
      <p>Hier verwaltest du lokale Modelle auf LIARA. Die Aufgabenverteilung im Cluster bleibt unverändert.</p>
      <div className="model-actions">
        <Link aria-current={!catalog ? 'page' : undefined} to="/admin/models">Installiert</Link>
        <Link aria-current={catalog ? 'page' : undefined} to="/admin/models?view=download">Modell laden</Link>
        <button disabled={loading} onClick={() => load()}>Aktualisieren</button>
      </div>
      {inventory && <p>{inventory.models.length} lokale Modelle · {inventory.total_size_gb.toLocaleString('de-DE')} GB laut Ollama</p>}
      {pending && <p role="status">Prüfe Speicherplatz für {pending} …</p>}
      {Object.entries(statuses).map(([name, data]) => (
        <DownloadProgress key={name} name={name} data={data} onCancel={cancelDownload} />
      ))}
      {error && <p role="alert">{error}</p>}
      {loading ? <p role="status">Lade Modelle …</p> : (
        <ul aria-label={catalog ? 'Modellkatalog' : 'Lokale Modelle'}>
          {models?.map(model => (
            <li key={model.name}>
              <strong>{model.name}</strong>
              <span>{model.size}</span>
              {!catalog && (
                <button className="model-danger" disabled={!!deleting || requested.includes(model.name)}
                  aria-label={model.name + ' löschen'} onClick={() => removeModel(model)}>
                  {deleting === model.name ? 'Wird gelöscht …' : 'Löschen'}
                </button>
              )}
              {catalog && (installed.has(model.name) ? <span>Installiert</span> :
                <button disabled={!!pending || requested.includes(model.name)} onClick={() => download(model)}>
                  {requested.includes(model.name) ? 'Wird geladen …' : 'Herunterladen'}
                </button>)}
            </li>
          ))}
        </ul>
      )}
      {!loading && !error && !models?.length && <p>Keine Modelle vorhanden.</p>}
    </section>
  );
}
