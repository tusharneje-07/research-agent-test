import React, { useState } from 'react';
import { createRoot } from 'react-dom/client';
import ReactMarkdown from 'react-markdown';
import { ArrowUp, Check, CircleAlert, LoaderCircle } from 'lucide-react';
import './index.css';

type EventItem = { request_id: string; sequence: number; tool_name: string; status: string; message: string; data: Record<string, any> };
type Result = { markdown: string; metrics?: { duration_seconds?: number; sources?: number } };
const labels: Record<string, string> = { research: 'research', query_research_planning: 'Analyzing your question', web_search: 'Searching the web', web_extract: 'Reading websites', query_evidence_evaluation: 'Evaluating sources', query_answer: 'Generating answer' };

function App() {
  const [query, setQuery] = useState(''); const [events, setEvents] = useState<EventItem[]>([]); const [result, setResult] = useState<Result | null>(null); const [busy, setBusy] = useState(false); const [error, setError] = useState('');
  async function run() {
    if (!query.trim() || busy) return;
    setBusy(true); setEvents([]); setResult(null); setError('');
    try {
      const response = await fetch('/api/research', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ query }) });
      if (!response.ok) throw new Error('The research service could not start.');
      const reader = response.body?.getReader(); if (!reader) throw new Error('Streaming is not supported by this browser.');
      const decoder = new TextDecoder(); let buffer = '';
      while (true) {
        const { value, done } = await reader.read(); if (done) break;
        buffer += decoder.decode(value, { stream: true }); const chunks = buffer.split('\n\n'); buffer = chunks.pop() || '';
        for (const chunk of chunks) {
          const line = chunk.split('\n').find((item) => item.startsWith('data: ')); if (!line) continue;
          const event: EventItem = JSON.parse(line.slice(6));
          if (event.status === 'research_completed') setResult({ markdown: event.data.markdown, metrics: event.data.metrics });
          else if (event.status === 'research_failed') setError(event.data?.error || event.message);
          else if (event.status !== 'heartbeat') setEvents((current) => [...current, event]);
        }
      }
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Something went wrong.'); } finally { setBusy(false); }
  }
  return <main className="min-h-screen bg-night text-slate-200"><section className="mx-auto flex min-h-screen w-full max-w-3xl flex-col px-5 py-10 sm:px-8">
    <header className="mb-16"><p className="text-xs font-semibold uppercase tracking-[0.24em] text-slate-500">Research</p><h1 className="mt-3 text-2xl font-medium tracking-tight text-slate-100">Ask a question</h1></header>
    <form onSubmit={(event) => { event.preventDefault(); void run(); }} className="flex items-center gap-3 border-b border-slate-700 pb-3"><input value={query} onChange={(event) => setQuery(event.target.value)} disabled={busy} autoFocus placeholder="What do you want to research?" className="min-w-0 flex-1 bg-transparent text-lg text-slate-100 outline-none placeholder:text-slate-600" /><button aria-label="Start research" disabled={busy || !query.trim()} className="text-slate-400 transition hover:text-white disabled:opacity-30">{busy ? <LoaderCircle size={19} className="animate-spin" /> : <ArrowUp size={20} />}</button></form>
    {(events.length > 0 || busy || error) && <section className="mt-10 space-y-3 text-sm">{events.map((event) => <div key={`${event.sequence}-${event.tool_name}`} className="flex gap-3 leading-6"><span className={event.status === 'tool_failed' || event.status === 'research_failed' ? 'mt-1 text-red-400' : 'mt-1 text-emerald-400'}>{event.status === 'tool_failed' ? <CircleAlert size={15} /> : <Check size={15} />}</span><div><p className="text-slate-200">{labels[event.tool_name] || event.tool_name}</p><p className="text-slate-500">{event.tool_name} · {event.message}{event.data?.count ? ` · ${event.data.count} found` : ''}{event.data?.round && event.tool_name === 'web_search' ? ` · round ${event.data.round}` : ''}</p></div></div>)}{busy && <div className="flex gap-3 leading-6"><LoaderCircle size={15} className="mt-1 animate-spin text-slate-400" /><p className="text-slate-500">Thinking</p></div>}{error && <div className="flex gap-3 text-red-400"><CircleAlert size={15} className="mt-1 shrink-0" /><p>{error}</p></div>}</section>}
    {result?.markdown && <article className="markdown mt-14 border-t border-slate-800 pt-10"><ReactMarkdown>{result.markdown}</ReactMarkdown>{result.metrics && <p className="mt-10 text-xs text-slate-600">{result.metrics.sources ?? 0} sources · {result.metrics.duration_seconds ?? 0}s</p>}</article>}
  </section></main>;
}
createRoot(document.getElementById('root')!).render(<React.StrictMode><App /></React.StrictMode>);
