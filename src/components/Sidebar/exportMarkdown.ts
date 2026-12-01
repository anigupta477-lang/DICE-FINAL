import type { ResearchProgressState, SourceStatus } from '../../types/dice';

const SOURCE_STATUS_LABELS: Record<SourceStatus, string> = {
  queued: 'Queued',
  reviewing: 'Currently Reviewing',
  reviewed: 'Reviewed',
  skipped: 'Skipped',
  failed: 'Failed',
};

export function formatResearchMarkdown(research: ResearchProgressState): string {
  const lines: string[] = [];
  lines.push(`# DICE Research Record${research.query ? `: ${research.query}` : ''}`);
  lines.push('');
  lines.push('- **AI Synthesis**: Disabled for V1');

  const validationLabel =
    research.validationStatus === 'passed'
      ? 'Passed'
      : research.validationStatus === 'failed'
        ? 'Failed'
        : research.validationStatus === 'flagged'
          ? 'Flagged'
          : research.validationStatus === 'running'
            ? 'Running'
            : 'Pending';
  lines.push(
    `- **Evidence Validation**: ${validationLabel}${
      research.validationNotes ? ` (${research.validationNotes})` : ''
    }`,
  );
  lines.push('');

  if (research.sources.length > 0) {
    lines.push('## Sources');
    for (const source of research.sources) {
      const statusLabel = SOURCE_STATUS_LABELS[source.status] ?? source.status;
      lines.push(
        `${source.order + 1}. [${source.title || source.url}](${source.url}) — ${statusLabel}${
          source.error ? ` (${source.error})` : ''
        }`,
      );
    }
    lines.push('');
  }

  if (research.highlights.length > 0) {
    lines.push('## Verbatim Quotations');
    for (const highlight of research.highlights) {
      lines.push(`> ${highlight.passage}`);
      lines.push(`> — [${highlight.sourceTitle || highlight.sourceUrl}](${highlight.sourceUrl})`);
      lines.push('');
    }
  }

  if (research.notes.length > 0) {
    lines.push('## Personal Notes');
    const sourceById = new Map(research.sources.map((s) => [s.id, s]));
    const highlightById = new Map(research.highlights.map((h) => [h.id, h]));

    for (const note of research.notes) {
      const source = sourceById.get(note.sourceId);
      const sourceRef = source
        ? `[${source.title || source.url}](${source.url})`
        : note.sourceId;
      const linkedHighlight = note.highlightId ? highlightById.get(note.highlightId) : undefined;
      const highlightRef = linkedHighlight
        ? ` _(linked quote: "${linkedHighlight.passage.slice(0, 80)}${
            linkedHighlight.passage.length > 80 ? '...' : ''
          }")_`
        : '';
      lines.push(`- ${note.text} — ${sourceRef}${highlightRef}`);
    }
    lines.push('');
  }

  if (research.citations.length > 0) {
    lines.push('## Citations');
    for (const citation of research.citations) {
      lines.push(`- [${citation.title}](${citation.url})`);
    }
    lines.push('');
  }

  return lines.join('\n').trim();
}
