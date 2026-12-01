import { useEffect, useRef, type KeyboardEvent, type MouseEvent, type PointerEvent } from 'react';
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
  const { orbVisualState, listening, subscribeAudioLevel } = useOrbState({ role: 'orb' });
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const pointerStartRef = useRef<PointerStart | null>(null);

  // Real audio levels go straight to CSS custom properties: no React re-render per frame.
  useEffect(() => {
    return subscribeAudioLevel((sample) => {
      const el = wrapperRef.current;
      if (!el) return;
      if (!sample) {
        el.removeAttribute('data-level');
        el.style.removeProperty('--dice-orb-level');
        el.style.removeProperty('--dice-orb-band-low');
        el.style.removeProperty('--dice-orb-band-mid');
        el.style.removeProperty('--dice-orb-band-high');
        return;
      }
      if (el.getAttribute('data-level') !== 'live') el.setAttribute('data-level', 'live');
      el.style.setProperty('--dice-orb-level', sample.level.toFixed(3));
      el.style.setProperty('--dice-orb-band-low', sample.bands[0].toFixed(3));
      el.style.setProperty('--dice-orb-band-mid', sample.bands[1].toFixed(3));
      el.style.setProperty('--dice-orb-band-high', sample.bands[2].toFixed(3));
    });
  }, [subscribeAudioLevel]);

  const handlePointerDown = (event: PointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0) {
      return;
    }
    event.currentTarget.setPointerCapture?.(event.pointerId);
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
      void startOrbDrag().catch((err) => console.warn('[DICE Orb] drag failed:', err));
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

  const handleKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      void toggleSidebar();
    }
  };

  return (
    <div className="dice-orb-stage" onContextMenu={handleContextMenu}>
      <div ref={wrapperRef} className="dice-orb-wrapper" data-state={orbVisualState}>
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
          onKeyDown={handleKeyDown}
        />
      </div>
    </div>
  );
}
