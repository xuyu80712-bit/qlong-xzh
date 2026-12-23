import React from 'react';
import { createRoot } from 'react-dom/client';
import BacktestWorkbench from './components/BacktestWorkbench';
import ScoringDashboard from './components/ScoringDashboard';
import SignalMonitorDashboard from './components/SignalMonitorDashboard';
import StrategyEditor from './components/StrategyEditor';

const App = () => (
  <div style={{ fontFamily: 'sans-serif', maxWidth: 1100, margin: '0 auto', padding: 24 }}>
    <h1>QLONG-XZH 量化研究</h1>
    <section>
      <StrategyEditor onStrategyChange={() => {}} errors={[]} />
    </section>
    <section>
      <BacktestWorkbench onResult={() => {}} />
    </section>
    <section>
      <ScoringDashboard onScoreUpdate={() => {}} />
    </section>
    <section>
      <SignalMonitorDashboard onSignalDetected={() => {}} />
    </section>
  </div>
);

createRoot(document.getElementById('root')!).render(<App />);
