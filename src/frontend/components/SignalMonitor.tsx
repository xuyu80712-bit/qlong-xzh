/**
 * Signal Monitor - 信号监控台组件
 */

import React, { useState, useEffect } from 'react';

interface Signal {
  id: string;
  timestamp: Date;
  stock: string;
  type: string;
  score: number;
  factors: Record<string, number>;
}

const SignalMonitor: React.FC = () => {
  const [signals, setSignals] = useState<Signal[]>([]);

  // 模拟实时信号更新
  useEffect(() => {
    const interval = setInterval(() => {
      // TODO: 实际应从事件总线订阅信号事件
      const newSignal: Signal = {
        id: Date.now().toString(),
        timestamp: new Date(),
        stock: '600000.XSHG',
        type: 'BUY',
        score: Math.random() * 100,
        factors: {
          momentum: Math.random() * 50,
          volatility: Math.random() * 50,
        },
      };
      setSignals(prev => [newSignal, ...prev].slice(0, 50));
    }, 1000);

    return () => clearInterval(interval);
  }, []);

  return (
    <div className="signal-monitor">
      <h2>信号监控台</h2>
      
      <div className="signal-list">
        {signals.map((signal) => (
          <div key={signal.id} className={`signal-item ${signal.type === 'BUY' ? 'buy' : 'hold'}`}>
            <span className="stock">{signal.stock}</span>
            <span className="timestamp">{signal.timestamp.toLocaleTimeString()}</span>
            <span className="type">{signal.type}</span>
            <span className="score">Score: {signal.score.toFixed(2)}</span>
            <span className="factors">
              {Object.entries(signal.factors).map(([key, value]) => (
                <span key={key}>{key}: {value.toFixed(2)}</span>
              ))}
            </span>
          </div>
        ))}
      </div>
    </div>
  );
};

export default SignalMonitor;