/**
 * AI 对话页面（Chat）
 * 匹配 TSP 深色主题：智能问答（需配置 LLM）
 */

import React, { useState } from 'react';

interface Msg { role: 'ai' | 'me'; text: string }

const ChatPage: React.FC = () => {
  const [messages, setMessages] = useState<Msg[]>([
    { role: 'ai', text: '你好，我是 TSP 分析助手。可以问我：自选股表现、某只股票的估值与风险、板块要不要加仓等。' },
  ]);
  const [input, setInput] = useState('');

  const send = () => {
    const text = input.trim();
    if (!text) return;
    setMessages((m) => [...m, { role: 'me', text }]);
    setInput('');
    setMessages((m) => [
      ...m,
      { role: 'ai', text: '当前尚未配置 LLM 模型（如 deepseek），配置后即可智能问答。' },
    ]);
  };

  return (
    <div>
      <div className="page-title">AI 对话</div>
      <div className="page-desc">基于持仓与自选股的智能问答</div>

      <div className="card chat" style={{ height: 'calc(100vh - 170px)' }}>
        <div className="chat-log">
          {messages.map((m, i) => (
            <div key={i} className={`msg ${m.role}`}>{m.text}</div>
          ))}
        </div>
        <div className="chat-input">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && send()}
            placeholder="输入你的问题…"
          />
          <button className="btn" onClick={send}>发送</button>
        </div>
      </div>
    </div>
  );
};

export default ChatPage;
