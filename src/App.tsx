import { Orb } from './components/Orb/Orb';

function getWindowKind(): 'orb' | 'sidebar' {
  if (typeof window === 'undefined') {
    return 'orb';
  }
  const params = new URLSearchParams(window.location.search);
  return params.get('window') === 'sidebar' ? 'sidebar' : 'orb';
}

function SidebarPlaceholder() {
  return (
    <div
      style={{
        width: '100%',
        height: '100%',
        borderRadius: 'var(--dice-radius-lg)',
        background: 'var(--dice-surface-pure)',
        border: '1px solid var(--dice-border-hairline)',
        boxShadow: 'var(--dice-shadow-sidebar)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        color: 'var(--dice-ink-secondary)',
        fontSize: '13px',
      }}
    >
      DICE Sidebar
    </div>
  );
}

export function App() {
  const windowKind = getWindowKind();
  return windowKind === 'sidebar' ? <SidebarPlaceholder /> : <Orb />;
}

export default App;
