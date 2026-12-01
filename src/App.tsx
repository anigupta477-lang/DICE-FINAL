import { Orb } from './components/Orb/Orb';
import { Sidebar } from './components/Sidebar/Sidebar';

function getWindowKind(): 'orb' | 'sidebar' {
  if (typeof window === 'undefined') {
    return 'orb';
  }
  const params = new URLSearchParams(window.location.search);
  return params.get('window') === 'sidebar' ? 'sidebar' : 'orb';
}

export function App() {
  const windowKind = getWindowKind();
  return windowKind === 'sidebar' ? <Sidebar /> : <Orb />;
}

export default App;
