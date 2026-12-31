// Quick Entry home (desktop only, a Hermes desktop plugin).
//
// 1. Quick Entry said "Not connected" although Hermes was: the app sends the
//    quick window its state once, before that window listens, and again only
//    when the chat list changes. This sends it every second.
// 2. Quick Entry always starts on "Current chat", the chat in Hermes's main
//    window. While that window is hidden, this keeps the agent chat of HOME in
//    front there, so a prompt goes to it. No such chat: nothing changes.
// 3. "Send to" also lists every agent's own chat, HOME's first.
import { host } from '@hermes/plugin-sdk';

const HOME = { profile: 'default', name: 'Personal Assistant' };
const AGENT_CHAT = 'Bot Chat'; // Hermes's fixed title for an agent's own chat
const RECENT = 5;
const LIST_EVERY = 60; // seconds between reads of the chat list

export default {
  id: 'quick-entry-home',
  name: 'Quick Entry home',
  description: 'Keeps Quick Entry connected and sends its prompts to one chat.',
  register(ctx) {
    const quick = window.hermesDesktop?.quickEntry;
    // The quick window, HUD and extra windows load with ?win=...; only the main one acts.
    if (!quick?.pushState || new URLSearchParams(window.location.search).get('win')) return;

    const log = text => host.traceIdentityChange?.('quick-entry-home', 'state', text);
    let sessions = null;
    let home = null;
    let ticks = 0;
    let loading = false;
    let disposed = false;

    const connected = () => host.state.gateway.get() === 'open';
    const byTitle = async (title, profile) => {
      const r = await host.request('session.list', { title, include_hidden: true, ...(profile ? { profile } : {}) });
      const s = r?.sessions?.[0];
      return s ? s.resolved_id || s.id : null;
    };

    async function load() {
      if (loading || !connected()) return;
      loading = true;
      try {
        const pinned = [];
        home = await byTitle(AGENT_CHAT, HOME.profile);
        if (home) pinned.push({ id: home, title: HOME.name });
        const roster = await host.agents().catch(() => null);
        const here = host.state.connectionId.get();
        for (const a of roster?.agents ?? []) {
          if (a.connectionId !== here || !a.profile || a.profile === HOME.profile) continue;
          const id = await byTitle(AGENT_CHAT, a.profile).catch(() => null);
          const name = a.profile.replace(/[-_]+/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
          if (id) pinned.push({ id, title: name });
        }
        // Filtered on the server: scheduled jobs write hundreds of chats a day.
        const query = 'limit=20&offset=0&min_messages=1&archived=exclude&order=recent&profile=default&exclude_sources=cron,oneshot';
        const recent = (await window.hermesDesktop.api({ connectionId: here, path: `/api/profiles/sessions?${query}` }))?.sessions ?? [];
        const rest = recent
          .filter(s => !pinned.some(p => p.id === s.id))
          .slice(0, RECENT)
          .map(s => ({ id: s.id, title: s.title?.trim() || s.preview?.trim() || s.id }));
        sessions = [...pinned, ...rest];
        log(`${HOME.name}'s chat ${home ? 'found' : 'missing'} pinned=${pinned.length} recent=${rest.length}`);
      } catch (error) {
        log(`list failed: ${error?.message ?? error}`);
      } finally {
        loading = false;
      }
    }

    function goHome() {
      if (disposed || !document.hidden || !home || !connected()) return;
      if (host.state.focusedStoredSessionId.get() === home) return log(`${HOME.name}'s chat in front`);
      host.openSession(home, { profile: HOME.profile }).then(
        () => log(`${HOME.name}'s chat in front`),
        error => log(`open failed: ${error?.message ?? error}`),
      );
    }

    function tick() {
      if (disposed) return;
      if (connected() && (sessions === null ? ticks % 5 === 0 : ticks % LIST_EVERY === 0)) void load();
      ticks += 1;
      // Until the first list is in, the app's own (late) message is all there is.
      if (sessions) quick.pushState({ connected: connected(), locale: document.documentElement.lang || 'en', sessions });
      if (ticks % 5 === 0) goHome();
    }

    // A hidden page's own timers slow down to one a minute; a worker's don't.
    let stop;
    try {
      const url = URL.createObjectURL(new Blob(['setInterval(() => postMessage(0), 1000)'], { type: 'text/javascript' }));
      const worker = new Worker(url);
      worker.onmessage = tick;
      stop = () => { worker.terminate(); URL.revokeObjectURL(url); };
    } catch {
      const timer = setInterval(tick, 1000);
      stop = () => clearInterval(timer);
    }
    ctx.onDispose(() => { disposed = true; stop(); });
  },
};
