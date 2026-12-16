import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useLocalRuntime,
  type ChatModelAdapter,
  type TextContentPartProps,
  type ToolCallContentPartProps,
  type ThreadMessage,
} from '@assistant-ui/react';
import { ArrowUp, Check, ChevronDown, CircleAlert, LoaderCircle } from 'lucide-react';
import './index.css';

type EventItem = { request_id: string; sequence: number; tool_name: string; status: string; message: string; data: Record<string, any> };
type ResourceLevel = 'low' | 'high' | 'max';
const labels: Record<string, string> = { research: 'research', query_research_planning: 'Analyzing your question', web_search: 'Searching the web', web_extract: 'Reading websites', query_evidence_evaluation: 'Evaluating sources', query_citation_validation: 'Checking citations', query_answer: 'Generating answer' };
const prompts = ['Compare open source vector databases', 'What is the latest stable Python version?', 'Research memory for AI support agents', 'Explain an API with examples'];

function textFromMessage(message: ThreadMessage | undefined) {
  if (!message || message.role !== 'user') return '';
  return message.content.filter((part) => part.type === 'text').map((part) => part.text).join('\n');
}

function createResearchAdapter(getResourceLevel: () => ResourceLevel): ChatModelAdapter {
  return {
    async *run({ messages, abortSignal }) {
      const query = textFromMessage([...messages].reverse().find((message) => message.role === 'user'));
      const response = await fetch('/api/research', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query, resource_level: getResourceLevel() }), signal: abortSignal });
      if (!response.ok) throw new Error('The research service could not start.');
      const reader = response.body?.getReader();
      if (!reader) throw new Error('Streaming is not supported by this browser.');
      const decoder = new TextDecoder(); let buffer = ''; const calls = new Map<string, any>();
      const content = (answer?: string) => [...calls.values(), ...(answer ? [{ type: 'text' as const, text: answer }] : [])];
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split('\n\n'); buffer = chunks.pop() || '';
        for (const chunk of chunks) {
          const line = chunk.split('\n').find((item) => item.startsWith('data: '));
          if (!line) continue;
          const event: EventItem = JSON.parse(line.slice(6));
          if (event.status === 'research_completed') {
            yield { content: content(event.data.markdown) };
          } else if (event.status === 'research_failed') {
            const id = `research-failed-${event.sequence}`;
            calls.set(id, { type: 'tool-call', toolCallId: id, toolName: 'research', args: {}, argsText: '{}', result: { message: event.message, ...event.data }, isError: true });
            yield { content: content(`**Research failed**\n\n${event.data?.error || event.message}`) };
          } else if (event.status !== 'heartbeat') {
            const round = event.data?.round ?? 1;
            const id = event.tool_name === 'research'
              ? `research-${event.status}-${event.sequence}`
              : `${event.tool_name}-${round}`;
            if (event.status === 'tool_started') {
              const previous = calls.get(id);
              calls.set(id, { type: 'tool-call', toolCallId: id, toolName: event.tool_name, args: event.data || {}, argsText: JSON.stringify(event.data || {}), ...(previous?.result ? { result: previous.result } : {}) });
            } else if (event.status === 'tool_completed' || event.status === 'tool_failed') {
              const previous = calls.get(id) || { type: 'tool-call', toolCallId: id, toolName: event.tool_name, args: {}, argsText: '{}' };
              calls.set(id, { ...previous, result: event.data || { message: event.message }, isError: event.status === 'tool_failed' });
            } else if (event.status === 'research_depth_changed') {
              calls.set(id, { type: 'tool-call', toolCallId: id, toolName: 'research', args: event.data || {}, argsText: JSON.stringify(event.data || {}), result: { message: event.message } });
            }
            if (event.status !== 'research_started') yield { content: content() };
          }
        }
      }
    },
  };
}

function MarkdownPart({ text }: TextContentPartProps) {
  return <div className="markdown"><ReactMarkdown
    remarkPlugins={[remarkGfm]}
    components={{
      pre: ({ children }) => <pre className="markdown-code-block">{children}</pre>,
      code: ({ className, children, ...props }) => <code className={className ? `markdown-code ${className}` : 'markdown-inline-code'} {...props}>{children}</code>,
      a: ({ href, children, ...props }) => {
        const isCitation = /^https?:\/\//.test(href || '') && /^S\d+$/.test(String(children));
        return <a className={isCitation ? 'citation-reference' : undefined} href={href} target={/^https?:/.test(href || '') ? '_blank' : undefined} rel="noreferrer" {...props}>{children}</a>;
      },
    }}
  >{text}</ReactMarkdown></div>;
}

function fieldLabel(name: string) {
  return name.replace(/_/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function hasValue(value: unknown): boolean {
  if (value === null || value === undefined || (typeof value === 'string' && !value.trim())) return false;
  if (Array.isArray(value)) return value.some(hasValue);
  if (typeof value === 'object') return Object.values(value as Record<string, unknown>).some(hasValue);
  return true;
}

function StructuredValue({ value }: { value: unknown }): React.ReactNode {
  if (value === null || value === undefined || value === '') return <span className="data-empty">—</span>;
  if (typeof value === 'string' && /^https?:\/\/\S+$/.test(value)) {
    return <a className="data-link" href={value} target="_blank" rel="noreferrer">{value}</a>;
  }
  if (Array.isArray(value)) {
    if (!value.length) return <span className="data-empty">None</span>;
    return <ul className="data-list">{value.map((item, index) => <li key={index}><StructuredValue value={item} /></li>)}</ul>;
  }
  if (typeof value === 'object') {
    const fields = Object.entries(value as Record<string, unknown>);
    if (!fields.length) return <span className="data-empty">None</span>;
    return <dl className="data-object">{fields.map(([key, item]) => <div className="data-row" key={key}><dt>{fieldLabel(key)}</dt><dd><StructuredValue value={item} /></dd></div>)}</dl>;
  }
  return <span>{String(value)}</span>;
}

function ToolData({ label, value }: { label: string; value: unknown }) {
  return <section className="tool-data"><h4>{label}</h4><StructuredValue value={value} /></section>;
}

function ResearchTool({ toolName, args, result, status, isError }: ToolCallContentPartProps) {
  const title = labels[toolName] || toolName;
  const urls = Array.isArray(args?.urls) ? args.urls as string[] : [];
  const summary = toolName === 'web_extract' && urls.length ? `${urls.length} websites` : toolName === 'web_search' && args?.round ? `round ${args.round}` : '';
  const active = status.type === 'running';
  const [open, setOpen] = useState(false);
  const complete = status.type === 'complete';
  return <details className="aui-tool-card" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
    <summary className="aui-tool-summary">
      <ChevronDown size={15} className="tool-chevron" />
      <span className="tool-title">{toolName === 'research' ? (result as any)?.message || title : title}</span>
      {summary && <span className="tool-chip">{summary}</span>}
      <span className={`tool-state ${isError || status.type === 'incomplete' ? 'failed' : complete ? 'complete' : ''}`}>{active ? <LoaderCircle size={17} className="spin" /> : isError || status.type === 'incomplete' ? <CircleAlert size={17} /> : <Check size={18} />}</span>
    </summary>
    <div className="aui-tool-details">
      <p className="tool-tech-name">{toolName} · {title}</p>
      {urls.length > 0 && <div className="scan-list"><p>Scanning these websites</p>{urls.map((url) => <a key={url} href={url} target="_blank" rel="noreferrer">{url}</a>)}</div>}
      {hasValue(result) && <ToolData label="Result" value={result} />}
    </div>
  </details>;
}

function UserMessage() {
  return <MessagePrimitive.Root className="aui-user-message"><MessagePrimitive.Content components={{ Text: ({ text }) => <p>{text}</p> }} /></MessagePrimitive.Root>;
}

function AssistantMessage() {
  const toolRenderers = Object.fromEntries(Object.keys(labels).map((name) => [name, ResearchTool]));
  return <MessagePrimitive.Root className="aui-assistant-message"><MessagePrimitive.Content components={{ Text: MarkdownPart, tools: { by_name: toolRenderers } }} /></MessagePrimitive.Root>;
}

function Welcome({ resourceLevel, onResourceLevelChange }: { resourceLevel: ResourceLevel; onResourceLevelChange: (level: ResourceLevel) => void }) {
  return <div className="welcome"><h1>How can I help you research today?</h1>
    <div className="welcome-composer"><Composer resourceLevel={resourceLevel} onResourceLevelChange={onResourceLevelChange} /></div>
    <div className="suggestions">{prompts.map((prompt) => <ThreadPrimitive.Suggestion key={prompt} prompt={prompt} autoSend className="suggestion">{prompt}</ThreadPrimitive.Suggestion>)}</div>
  </div>;
}

function ResourceLevelPicker({ value, onChange }: { value: ResourceLevel; onChange: (level: ResourceLevel) => void }) {
  const [open, setOpen] = useState(false);
  const pickerRef = useRef<HTMLDivElement>(null);
  const options: { value: ResourceLevel; name: string; count: number }[] = [
    { value: 'low', name: 'Low', count: 4 },
    { value: 'high', name: 'High', count: 8 },
    { value: 'max', name: 'Max', count: 12 },
  ];
  const selected = options.find((option) => option.value === value) || options[1];

  useEffect(() => {
    if (!open) return;
    const closeOnOutsideClick = (event: PointerEvent) => {
      if (event.target instanceof Node && !pickerRef.current?.contains(event.target)) setOpen(false);
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('pointerdown', closeOnOutsideClick);
    document.addEventListener('keydown', closeOnEscape);
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsideClick);
      document.removeEventListener('keydown', closeOnEscape);
    };
  }, [open]);

  return <div className="depth-picker" ref={pickerRef}>
    <button type="button" className="depth-trigger" aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen((current) => !current)}>
      <span className="depth-trigger-label">Research depth</span>
      <span className="depth-trigger-value">{selected.name} · {selected.count} resources</span>
      <ChevronDown size={14} className={open ? 'depth-trigger-icon is-open' : 'depth-trigger-icon'} aria-hidden="true" />
    </button>
    {open && <div className="depth-menu" role="listbox" aria-label="Research depth">
      {options.map((option) => <button key={option.value} type="button" role="option" aria-selected={value === option.value} className="depth-option" onClick={() => { onChange(option.value); setOpen(false); }}>
        <span className="depth-option-name">{option.name}</span>
        <span className="depth-option-count">{option.count} resources</span>
        {value === option.value && <Check size={15} className="depth-option-check" aria-hidden="true" />}
      </button>)}
    </div>}
  </div>;
}

function Composer({ resourceLevel, onResourceLevelChange }: { resourceLevel: ResourceLevel; onResourceLevelChange: (level: ResourceLevel) => void }) {
  return <ComposerPrimitive.Root className="aui-composer">
    <ComposerPrimitive.Input autoFocus placeholder="Send a message..." submitOnEnter />
    <div className="composer-actions"><span className="composer-hint">Research Agent · Gemini</span><div className="composer-controls">
      <ResourceLevelPicker value={resourceLevel} onChange={onResourceLevelChange} />
      <ComposerPrimitive.Send className="composer-send" aria-label="Send message"><ArrowUp size={18} /></ComposerPrimitive.Send>
    </div></div>
  </ComposerPrimitive.Root>;
}

function ChatLayout({ resourceLevel, onResourceLevelChange }: { resourceLevel: ResourceLevel; onResourceLevelChange: (level: ResourceLevel) => void }) {
  return <main className="app-layout">
    <section className="chat-panel">
      <header className="topbar"><span>New chat</span></header>
      <ThreadPrimitive.Root className="aui-thread">
        <ThreadPrimitive.Viewport autoScroll className="thread-viewport">
          <ThreadPrimitive.Empty><Welcome resourceLevel={resourceLevel} onResourceLevelChange={onResourceLevelChange} /></ThreadPrimitive.Empty>
          <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage }} />
          <ThreadPrimitive.If empty={false}><div className="thread-bottom"><div className="thread-composer"><Composer resourceLevel={resourceLevel} onResourceLevelChange={onResourceLevelChange} /></div></div></ThreadPrimitive.If>
        </ThreadPrimitive.Viewport>
      </ThreadPrimitive.Root>
    </section>
  </main>;
}

function App() {
  const [resourceLevel, setResourceLevel] = useState<ResourceLevel>('high');
  const resourceLevelRef = useRef(resourceLevel);
  resourceLevelRef.current = resourceLevel;
  const adapter = useMemo(() => createResearchAdapter(() => resourceLevelRef.current), []);
  const runtime = useLocalRuntime(adapter);
  return <AssistantRuntimeProvider runtime={runtime}><ChatLayout resourceLevel={resourceLevel} onResourceLevelChange={setResourceLevel} /></AssistantRuntimeProvider>;
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);
