import type { ResearchProgressState } from '../../types/dice';

export interface ResearchProgressProps {
  research: ResearchProgressState;
}

export function ResearchProgress({ research }: ResearchProgressProps) {
  const { totalSources, processedSources, synthesisProgress, state } = research;

  let percent = 0;
  if (state === 'completed') {
    percent = 100;
  } else if (state === 'synthesis_running' || state === 'validation_running') {
    percent = Math.max(0, Math.min(100, synthesisProgress));
  } else if (totalSources > 0) {
    percent = Math.round((processedSources / totalSources) * 100);
  }

  return (
    <section className="dice-section" aria-label="Research progress">
      <div className="dice-section-header">
        <span className="dice-section-title">Sources</span>
        <span className="dice-progress-count">
          {processedSources} / {totalSources}
        </span>
      </div>
      <div
        className="dice-progress-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-label="Research progress"
      >
        <div
          className={`dice-progress-fill${state === 'failed' ? ' dice-progress-fill--error' : ''}`}
          style={{ width: `${percent}%` }}
        />
      </div>
    </section>
  );
}
