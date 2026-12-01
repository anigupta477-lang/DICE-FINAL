import { useEffect, useState } from 'react';
import {
  getRamSnapshot,
  isTauriRuntime,
  type RamCategoryStats,
  type RamSnapshot,
} from '../../services/desktop';
import { formatRamBytes } from './formatRam';
import './RamMonitor.css';

const POLL_INTERVAL_MS = 3000;

interface RamMonitorProps {
  visible: boolean;
}

const CATEGORIES: Array<{ key: keyof Omit<RamSnapshot, 'system_total_bytes'>; label: string }> = [
  { key: 'desktop_app', label: 'Desktop App' },
  { key: 'backend', label: 'Python Backend' },
  { key: 'playwright_chromium', label: 'Playwright Chromium' },
];

export function RamMonitor({ visible }: RamMonitorProps) {
  const [expanded, setExpanded] = useState(false);
  const [snapshot, setSnapshot] = useState<RamSnapshot | null>(null);

  const inTauri = isTauriRuntime();

  useEffect(() => {
    if (!inTauri || !visible || !expanded) {
      return;
    }

    let cancelled = false;

    const poll = async () => {
      try {
        const next = await getRamSnapshot();
        if (!cancelled) {
          setSnapshot(next);
        }
      } catch {
        // Keep last known snapshot on transient invoke errors.
      }
    };

    void poll();
    const timer = window.setInterval(() => {
      void poll();
    }, POLL_INTERVAL_MS);

    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [inTauri, visible, expanded]);

  if (!inTauri) {
    return null;
  }

  return (
    <section className="dice-section dice-ram-section" aria-label="Memory monitor">
      <button
        type="button"
        className="dice-ram-toggle"
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
      >
        <span>Memory Monitor</span>
        <span className="dice-ram-chevron">{expanded ? '▾' : '▸'}</span>
      </button>

      {expanded && (
        <div className="dice-ram-body">
          {CATEGORIES.map(({ key, label }) => {
            const stats: RamCategoryStats | undefined = snapshot?.[key];
            const currentText = formatRamBytes(stats?.current);
            const isUnavailable = stats?.current === null || stats?.current === undefined;

            return (
              <div key={key} className="dice-ram-row">
                <div className="dice-ram-row-header">
                  <span className="dice-ram-label">{label}</span>
                  <span
                    className={`dice-ram-current${isUnavailable ? ' is-unavailable' : ''}`}
                  >
                    {currentText}
                  </span>
                </div>
                <div className="dice-ram-meta">
                  <span>Base: {formatRamBytes(stats?.baseline)}</span>
                  <span>Peak: {formatRamBytes(stats?.peak)}</span>
                </div>
              </div>
            );
          })}

          <div className="dice-ram-total">
            System Total: {formatRamBytes(snapshot?.system_total_bytes)}
          </div>
        </div>
      )}
    </section>
  );
}
