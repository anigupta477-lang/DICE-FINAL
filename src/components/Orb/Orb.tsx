import { useRef, type MouseEvent, type PointerEvent } from 'react';
import { useOrbState } from '../../hooks/useOrbState';
import { startOrbDrag, toggleSidebar } from '../../services/desktop';
import './Orb.css';

const DRAG_THRESHOLD_PX = 4;

interface PointerStart {
  screenX: number;
  screenY: number;
  dragged: boolean;
}

/**
 * Floating 68px pearl-white Orb centered in the 112x112 transparent window.
 * Supports controlled pointer drag (>4px threshold) vs click-to-toggle-sidebar.
 */
export function Orb() {
  const { orbVisualState, listening } = useOrbState({ role: 'orb' });
  const pointerStartRef = useRef<PointerStart | null>(null);

  const handlePointerDown = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) {
      return;
    }
    pointerStartRef.current = {
      screenX: event.screenX,
      screenY: event.screenY,
      dragged: false,
    };
  };

  const handlePointerMove = (event: PointerEvent<HTMLButtonElement>) => {
    const start = pointerStartRef.current;
    if (!start || start.dragged) {
      return;
    }

    const dx = event.screenX - start.screenX;
    const dy = event.screenY - start.screenY;
    if (Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
      start.dragged = true;
      void startOrbDrag();
    }
  };

  const handlePointerUp = () => {
    const start = pointerStartRef.current;
    pointerStartRef.current = null;
    if (start && !start.dragged) {
      void toggleSidebar();
    }
  };

  const handlePointerCancel = () => {
    pointerStartRef.current = null;
  };

  const handleContextMenu = (event: MouseEvent<HTMLDivElement>) => {
    event.preventDefault();
  };

  return (
    <div className="dice-orb-stage" onContextMenu={handleContextMenu}>
      <div className="dice-orb-wrapper" data-state={orbVisualState}>
        <div className="dice-orb-glow" aria-hidden="true" />
        <div className="dice-orb-ring dice-orb-ring--primary" aria-hidden="true" />
        <div className="dice-orb-ring dice-orb-ring--secondary" aria-hidden="true" />
        <div className="dice-orb-halo" aria-hidden="true" />
        <button
          type="button"
          className="dice-orb"
          aria-label={`DICE Orb (${orbVisualState})`}
          aria-pressed={listening}
          onPointerDown={handlePointerDown}
          onPointerMove={handlePointerMove}
          onPointerUp={handlePointerUp}
          onPointerCancel={handlePointerCancel}
        />
      </div>
    </div>
  );
}
