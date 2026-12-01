import type { AgentActivityItem, AgentId, AgentStatus } from '../../types/dice';

export interface AgentActivityProps {
  agents: Record<AgentId, AgentActivityItem>;
}

const AGENT_ORDER: AgentId[] = ['scout_swarm', 'synthesis', 'gatekeeper'];

const STATUS_LABELS: Record<AgentStatus, string> = {
  idle: 'Idle',
  running: 'Running',
  waiting: 'Waiting',
  completed: 'Done',
  error: 'Error',
  stopped: 'Stopped',
};

export function AgentActivity({ agents }: AgentActivityProps) {
  return (
    <section className="dice-section" aria-label="Agent activity">
      <div className="dice-section-header">
        <span className="dice-section-title">Agents</span>
      </div>
      <ul className="dice-agent-list">
        {AGENT_ORDER.map((agentId) => {
          const agent = agents[agentId];
          return (
            <li key={agentId} className="dice-agent-row">
              <div className="dice-agent-name-wrap">
                <span
                  className={`dice-status-dot dice-status-dot--${agent.status}`}
                  aria-hidden="true"
                />
                <span className="dice-agent-name">{agent.label}</span>
                {agent.detail && (
                  <span className="dice-agent-detail" title={agent.detail}>
                    {agent.detail}
                  </span>
                )}
              </div>
              <span className={`dice-agent-badge dice-agent-badge--${agent.status}`}>
                {agentId === 'synthesis' ? 'Disabled (V1)' : STATUS_LABELS[agent.status]}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
