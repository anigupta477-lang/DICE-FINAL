import { useCallback, useEffect, useState } from 'react';
import {
  hideSidebar,
  isSidebarVisible,
  onSidebarVisibility,
  openSidebarNearOrb,
  toggleSidebar,
} from '../services/desktop';

export interface UseSidebarResult {
  isVisible: boolean;
  toggle: () => Promise<boolean>;
  open: () => Promise<void>;
  hide: () => Promise<void>;
}

export function useSidebar(): UseSidebarResult {
  const [isVisible, setIsVisible] = useState(false);

  useEffect(() => {
    let active = true;
    let unlisten: (() => void) | undefined;

    void isSidebarVisible().then((visible) => {
      if (active) {
        setIsVisible(visible);
      }
    });

    void onSidebarVisibility(({ visible }) => {
      if (active) {
        setIsVisible(visible);
      }
    }).then((fn) => {
      if (active) {
        unlisten = fn;
      } else {
        fn();
      }
    });

    return () => {
      active = false;
      unlisten?.();
    };
  }, []);

  const toggle = useCallback(async () => {
    const visible = await toggleSidebar();
    setIsVisible(visible);
    return visible;
  }, []);

  const open = useCallback(async () => {
    await openSidebarNearOrb();
    setIsVisible(true);
  }, []);

  const hide = useCallback(async () => {
    await hideSidebar();
    setIsVisible(false);
  }, []);

  return {
    isVisible,
    toggle,
    open,
    hide,
  };
}
