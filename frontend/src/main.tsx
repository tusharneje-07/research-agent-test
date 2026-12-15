import React, { useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import ReactMarkdown from 'react-markdown';
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useLocalRuntime,
  type ChatModelAdapter,
  type TextContentPartProps,
  type ThreadMessage,
} from '@assistant-ui/react';
import { Check, CircleAlert, LoaderCircle } from 'lucide-react';
import './index.css';

type EventItem = { request_id: string; sequence: number; tool_name: string; status: string; message: string; data: Record<string, any> };
const labels: Record<string, string> = { research: 'research', query_research_planning: 'Analyzing your question', web_search: 'Searching the web', web_extract: 'Reading websites', query_evidence_evaluation: 'Evaluating sources', query_answer: 'Generating answer' };

function textFromMessage(message: ThreadMessage) {
  if (message.role !== 'user') return '';
  return message.content.filter((part) => part.type === 'text').map((part) => part.text).join('\n');
}

function createResearchAdapter(onStart: () => void, onEvent: (event: EventItem) => void, onFinished: () => void, onFailed: (message: string) => void): ChatModelAdapter {
  return {
    async *run({ messages, abortSignal }) {
      const query = textFromMessage([...messages].reverse().find((message) => message.role === 'user') as ThreadMessage);
      onStart();
      const response = await fetch('/api/research', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query }), signal: abortSignal });
      if (!response.ok) throw new Error('The research service could not start.');
      const reader = response.body?.getReader();
      if (!reader) throw new Error('Streaming is not supported by this browser.');
      const decoder = new TextDecoder(); let buffer = '';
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
            onFinished();
            yield { content: [{ type: 'text' as const, text: event.data.markdown }] };
          } else if (event.status === 'research_failed') {
            onFailed(event.data?.error || event.message);
            yield { content: [{ type: 'text' as const, text: `**Research failed**\n\n${event.data?.error || event.message}` }] };
          } else if (event.status !== 'heartbeat') onEvent(event);
        }
      }
    },
  };
}

function MarkdownPart({ text }: TextContentPartProps) {
  return <div className="markdown"><ReactMarkdown>{text}</ReactMarkdown></div>;
}

function UserMessage() {
  return <MessagePrimitive.Root className="aui-user-message"><MessagePrimitive.Content components={{ Text: ({ text }) => <p>{text}</p> }} /></MessagePrimitive.Root>;
}

function AssistantMessage() {
  return <MessagePrimitive.Root className="aui-assistant-message"><MessagePrimitive.Content components={{ Text: MarkdownPart }} /></MessagePrimitive.Root>;
}

function ResearchProgress({ events, busy, error }: { events: EventItem[]; busy: boolean; error: string }) {
  if (!events.length && !busy && !error) return null;
  return <section className="research-progress" aria-live="polite">
    {events.map((event) => <div key={`${event.sequence}-${event.tool_name}`} className="research-event">
      <span className={event.status === 'tool_failed' || event.status === 'research_failed' ? 'event-icon failed' : 'event-icon'}>{event.status === 'tool_failed' ? <CircleAlert size={14} /> : <Check size={14} />}</span>
      <div><p>{labels[event.tool_name] || event.tool_name}</p><small>{event.tool_name} · {event.message}{event.data?.count ? ` · ${event.data.count} found` : ''}{event.data?.round && event.tool_name === 'web_search' ? ` · round ${event.data.round}` : ''}</small></div>
    </div>)}
    {busy && <div className="research-event thinking"><LoaderCircle size={14} className="spin" /><small>Thinking</small></div>}
    {error && <div className="research-error"><CircleAlert size={14} />{error}</div>}
  </section>;
}

function Chat() {
  const [events, setEvents] = useState<EventItem[]>([]); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  const adapter = useMemo(() => createResearchAdapter(() => { setBusy(true); setEvents([]); setError(''); }, (event) => setEvents((current) => [...current, event]), () => setBusy(false), (message) => { setError(message); setBusy(false); }), []);
  const runtime = useLocalRuntime(adapter);
  return <AssistantRuntimeProvider runtime={runtime}><main className="research-app"><section className="research-shell">
    <header className="research-header"><p>Research</p><h1>Ask a question</h1></header>
    <ResearchProgress events={events} busy={busy} error={error} />
    <ThreadPrimitive.Root className="aui-thread">
      <ThreadPrimitive.Viewport autoScroll>
        <ThreadPrimitive.Messages components={{ UserMessage, AssistantMessage }} />
        <ComposerPrimitive.Root className="aui-composer"><ComposerPrimitive.Input autoFocus placeholder="What do you want to research?" submitOnEnter /><ComposerPrimitive.Send aria-label="Start research" /></ComposerPrimitive.Root>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  </section></main></AssistantRuntimeProvider>;
}

createRoot(document.getElementById('root')!).render(<React.StrictMode><Chat /></React.StrictMode>);
