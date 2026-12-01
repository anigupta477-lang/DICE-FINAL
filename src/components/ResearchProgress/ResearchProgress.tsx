import type { ResearchProgressState } from '../../types/dice';

export interface ResearchProgressProps {
  research: ResearchProgressState;
}

export function ResearchProgress({ research }: ResearchProgressProps) {
  const { totalSources, processedSources, state, currentStep, sources, highlights, notes } =
    research;
  const reviewedCount = sources.filter((s) => s.status === 'reviewed').length;
  const failedCount = sources.filter((s) => s.status === 'failed').length;

  let percent = 0;
  if (state === 'completed') {
    percent = 100;
  } else if (totalSources > 0) {
    percent = Math.round((processedSources / totalSources) * 100);
  }

  return (
    <section className="dice-section" aria-label="Research progress">
      <div className="dice-section-header">
        <span className="dice-section-title">Progress</span>
        <span className="dice-progress-count">
          {processedSources} / {totalSources}
          {failedCount > 0 && (
            <span className="dice-progress-failed"> · {failedCount} failed</span>
          )}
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
      <div className="dice-live-counts" aria-label="Live session counts">
        <span>{totalSources} discovered</span>
        <span>·</span>
        <span>{reviewedCount} reviewed</span>
        <span>·</span>
        <span>{highlights.length} highlights</span>
        <span>·</span>
        <span>{notes.length} notes</span>
      </div>
      {currentStep && (
        <p className="dice-progress-step" title={currentStep}>
          {currentStep}
        </p>
      )}
    </section>
  );
}
