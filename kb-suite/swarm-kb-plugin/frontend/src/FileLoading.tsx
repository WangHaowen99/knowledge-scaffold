// Progress while an original is read part by part (shared by the original-file viewers).
import { formatBytes } from './format';
import { Spinner } from './ui';

export type Load = { read: number; total: number | null };

export function Loading({ load }: { load: Load | null }) {
  const ratio = load?.total ? Math.min(1, load.read / load.total) : null;
  return (
    <div className="empty">
      <Spinner size={18} />
      {load && load.read > 0 ? (
        <div className="file-progress">
          {ratio !== null ? (
            <div className="progress">
              <div style={{ width: `${Math.round(ratio * 100)}%` }} />
            </div>
          ) : null}
          <span className="muted num">
            {formatBytes(load.read)}
            {load.total ? ` / ${formatBytes(load.total)}` : ''}
          </span>
        </div>
      ) : null}
    </div>
  );
}
