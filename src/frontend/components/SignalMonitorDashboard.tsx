import React, { useEffect, useState } from 'react';
import { api, SignalRecord } from '../api';

const SignalMonitorDashboard: React.FC<{ onSignalDetected: (signal: SignalRecord) => void }> = ({
  onSignalDetected,
}) => {
  const [signals, setSignals] = useState<SignalRecord[]>([]);
  const [isMonitoring, setIsMonitoring] = useState(false);
  const [lastUpdate, setLastUpdate] = useState<Date | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!isMonitoring) return;
    let cancelled = false;
    const load = async () => {
      try {
        const res = await api.getSignals(10);
        if (cancelled) return;
        setSignals(res.signals);
        setLastUpdate(new Date());
        res.signals.slice(0, 1).forEach(onSignalDetected);
      } catch (e) {
        if (!cancelled) setError(String(e));
      }
    };
    load();
    const timer = setInterval(load, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [isMonitoring, onSignalDetected]);

  return (
    <div style={{ padding: '20px' }}>
      <h2>信号监控台</h2>

      <div style={{ marginBottom: '15px' }}>
        <button onClick={() => setIsMonitoring(true)} disabled={isMonitoring} style={{ marginRight: '10px' }}>
          启动监控
        </button>
        <button onClick={() => setIsMonitoring(false)} disabled={!isMonitoring}>
          停止监控
        </button>
      </div>

      <div style={{ marginBottom: '15px' }}>
        <span>监控状态：{isMonitoring ? '运行中' : '已停止'}</span>
        <span style={{ marginLeft: '15px' }}>
          最后更新：{lastUpdate ? lastUpdate.toLocaleTimeString() : '从未更新'}
        </span>
      </div>

      {error && <div style={{ color: 'red' }}>{error}</div>}

      <div>
        <h3>最近信号（最多显示 10 条）：</h3>
        {signals.length === 0 ? (
          <p style={{ color: '#666' }}>暂无信号</p>
        ) : (
          signals.map((signal, index) => (
            <div
              key={`${signal.stock}-${signal.timestamp}-${index}`}
              style={{
                padding: '10px',
                marginBottom: '8px',
                border: '1px solid #ddd',
                borderRadius: '4px',
              }}
            >
              <div style={{ fontWeight: 'bold' }}>
                {signal.stock} - {signal.score.toFixed(2)}
              </div>
              <div style={{ fontSize: '12px', color: '#666' }}>
                信号类型：{signal.signal_type} | 时间：{signal.timestamp}
              </div>
              <div style={{ fontSize: '12px', color: '#666' }}>
                因子得分：{Object.entries(signal.factors)
                  .map(([k, v]) => `${k}=${v}`)
                  .join(', ')}
              </div>
            </div>
          ))
        )}
      </div>
    </div>
  );
};

export default SignalMonitorDashboard;
