/**
 * AI 对话页面（Chat）
 * 匹配 TSP 深色主题：数据驱动智能问答（识别股票代码返回真实行情摘要）
 */

import React, { useState } from 'react';
import { api } from '../api';

interface Msg { role: 'ai' | 'me'; text: string }

const ChatPage: React.FC = () => {
  const [messages, setMessages] = useState<Msg[]>([
    { role: 'ai', text: '你好，我是 TSP 分析助手。发送股票代码（如 600519 或 600519 300750），我会返回最新价、估值和近期走势。' },
  ]);
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);

  const send = async () => {
    const text = input.trim();
    if (!text || loading) return;
    setMessages((m) => [...m, { role: 'me', text }]);
    setInput('');
    setLoading(true);
    try {
      const res = await api.sendChat(text);
      setMessages((m) => [...m, { role: 'ai', text: res.reply }]);
    } catch (e) {
      setMessages((m) => [...m, { role: 'ai', text: `出错了：${e}` }]);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div>
      <div className="page-title">AI 对话</div>
      <div className="page-desc">基于通达信实时数据的智能问答</div>

      <div className="card chat" style={{ height: 'calc(100vh - 170px)' }}>
        <div className="chat-log">
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}`} style={{ whiteSpace: 'pre-line' }}>{m.text}</div>
          ))}
          {loading && <div className="msg ai" style={{ color: 'var(--muted)' }}>查询中…</div>}
        </div>
        <div className="chat-input">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && send()}
            placeholder="输入股票代码，如 600519"
          />
          <button className="btn" onClick={send} disabled={loading}>发送</button>
        </div>
      </div>
    </div>
  );
};

export default ChatPage;
