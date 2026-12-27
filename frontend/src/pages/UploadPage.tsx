import { useEffect, useState, type FormEvent } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { api, getAdminToken, setAdminToken } from '../api';
import type { DashboardStatus } from '../types';

const MAX_MB = 100;

export function UploadPage() {
  const navigate = useNavigate();
  const [status, setStatus] = useState<DashboardStatus | null>(null);
  const [token, setToken] = useState(getAdminToken());
  const [file, setFile] = useState<File | null>(null);
  // One idempotency key per selected file: retries of the same upload reuse it,
  // so a retried submit maps to the same job instead of creating duplicates.
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [phase, setPhase] = useState<'idle' | 'presigning' | 'uploading' | 'confirming'>('idle');
  const [error, setError] = useState('');

  useEffect(() => {
    api.dashboard().then(setStatus).catch(() => setStatus(null));
  }, []);

  const offline = status ? !status.live_gpu_enabled : false;
  const busy = phase !== 'idle';

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError('');
    if (!file) return setError('Please choose a video file.');
    if (!title.trim()) return setError('Please provide a title.');
    if (file.size > MAX_MB * 1024 * 1024) return setError(`File must be under ${MAX_MB} MiB.`);
    if (!token.trim()) return setError('An administrative bearer token is required to upload.');

    setAdminToken(token.trim());
    try {
      setPhase('presigning');
      const presign = await api.presignUpload({
        filename: file.name,
        content_type: file.type || 'video/mp4',
        size_bytes: file.size,
        title: title.trim(),
        description: description.trim(),
        idempotency_key: idempotencyKey,
      });

      setPhase('uploading');
      const putRes = await fetch(presign.upload_url, {
        method: 'PUT',
        headers: presign.headers,
        body: file,
      });
      if (!putRes.ok) throw new Error(`Direct upload failed (${putRes.status}).`);

      setPhase('confirming');
      const job = await api.confirmUpload(presign.media_id, idempotencyKey);
      navigate(`/videos/${job.media_id}`);
    } catch (err) {
      setError((err as Error).message);
      setPhase('idle');
    }
  }

  return (
    <div style={{ maxWidth: 720 }}>
      <h1 style={{ fontSize: '2rem', marginBottom: 8 }}>Upload a Video</h1>
      <p className="muted" style={{ marginBottom: 24 }}>
        Uploads go directly to object storage via a presigned URL, then enter the durable
        asynchronous GPU processing queue.
      </p>

      {offline && (
        <div className="banner banner-warn" role="status" data-testid="upload-offline-banner">
          <span>⚠</span>
          <span>
            <strong>{status?.offline_message}</strong> Uploads are disabled until an administrator
            enables the GPU node group so jobs never sit queued indefinitely. You can still{' '}
            <Link to="/library">explore the sample library</Link>.
          </span>
        </div>
      )}
      {error && <div className="banner banner-error" role="alert">{error}</div>}

      <form className="card" onSubmit={handleSubmit}>
        <label className="field">
          Administrative bearer token
          <input
            className="input"
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Required for authorised uploads"
            disabled={busy}
          />
        </label>
        <label className="field">
          Video file (MP4, WebM, MOV, MKV, MP3, WAV · max {MAX_MB} MiB, max 5 min)
          <input
            className="input"
            type="file"
            accept="video/mp4,video/webm,video/quicktime,video/x-matroska,audio/mpeg,audio/wav"
            onChange={(e) => {
              const f = e.target.files?.[0] || null;
              setFile(f);
              setIdempotencyKey(crypto.randomUUID());
              if (f && !title) setTitle(f.name.replace(/\.[^.]+$/, ''));
            }}
            disabled={busy || offline}
          />
        </label>
        <label className="field">
          Title
          <input
            className="input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={255}
            disabled={busy || offline}
          />
        </label>
        <label className="field">
          Description (optional)
          <textarea
            className="input"
            rows={3}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={2000}
            disabled={busy || offline}
          />
        </label>
        <div className="actions">
          <button
            type="submit"
            className="btn btn-primary"
            disabled={busy || offline || !file || !title.trim()}
            data-testid="submit-upload"
          >
            {busy && <span className="spinner" />}
            {phase === 'presigning'
              ? 'Authorizing…'
              : phase === 'uploading'
                ? 'Uploading to storage…'
                : phase === 'confirming'
                  ? 'Validating & queuing…'
                  : 'Upload & process'}
          </button>
          <Link to="/library" className="btn btn-secondary">
            Cancel
          </Link>
        </div>
      </form>
    </div>
  );
}
