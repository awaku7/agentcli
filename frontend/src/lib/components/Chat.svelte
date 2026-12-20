<script>
  import Message from './Message.svelte';
  import { onMessage, getMessages, getRoomId } from '../../lib/stores.svelte.js';
  import { extractHtmlFromText } from '../../lib/utils.js';
  import { t } from '../../lib/i18n.svelte.js';
  import { setArtifactHtml } from '../../lib/stores.svelte.js';

  let messages = $state([]);
  let roomId = $state('');
  $effect(() => { messages = getMessages(); });
  $effect(() => { roomId = getRoomId(); });
  let chatBox = $state(null);
  let streamState = $state({ id: null, active: false, done: false, text: '', reasoning: '' });
  // While streaming, only the last 8 reasoning lines are shown (as on
  // the CLI); the full text stays in streamState untouched.
  let streamReasoningTail = $derived(
    streamState.reasoning ? streamState.reasoning.split('\n').slice(-8).join('\n') : ''
  );
  let imageStreamState = $state({ src: '', mime: '', partial: false, visible: false });
  let lastMessageCount = 0;

  // Follow new content only while the reader is near the bottom.
  // A deliberate upward scroll pauses following until they scroll back down.
  let followLatest = true;
  let scrollScheduled = false;
  const bottomThreshold = 80;

  function handleChatScroll() {
    if (!chatBox) return;
    const distance = chatBox.scrollHeight - chatBox.scrollTop - chatBox.clientHeight;
    followLatest = distance <= bottomThreshold;
  }

  function scrollToBottom() {
    if (!followLatest || !chatBox || scrollScheduled) return;
    scrollScheduled = true;
    requestAnimationFrame(() => {
      requestAnimationFrame(() => {
        scrollScheduled = false;
        if (followLatest && chatBox) chatBox.scrollTop = chatBox.scrollHeight;
      });
    });
  }

  // Scroll on new messages
  $effect(() => {
    if (messages.length) scrollToBottom();
  });

  // Scroll during streaming (text or reasoning)
  $effect(() => {
    if (streamState.text || streamState.reasoning) scrollToBottom();
  });



  // Clear completed stream text when its final message arrives, or when a new
  // user turn begins (some providers only send the stream, not a final message).
  $effect(() => {
    const count = messages.length;
    const last = count > 0 ? messages[count - 1] : null;
    const newMessage = count > lastMessageCount;
    const newUserMessage = newMessage && last?.role === 'user';
    const newAssistantMessage = newMessage && last?.role === 'assistant';
    lastMessageCount = count;
    if ((newUserMessage && (streamState.active || streamState.done))
      || (newAssistantMessage && (streamState.active || streamState.done))
      || (streamState.done && last?.role === 'assistant')) {
      streamState = { id: null, active: false, done: false, text: '', reasoning: '' };
    }
  });

  // Scroll when stream ends
  $effect(() => {
    if (!streamState.active) scrollToBottom();
  });

  $effect(() => {
    const unsubStart = onMessage('streamStart', (id) => { streamState = { id, active: true, done: false, text: '', reasoning: '' }; });
    const unsubDelta = onMessage('streamDelta', (id, delta) => {
      if (streamState.active && streamState.id === id) {
        const newText = streamState.text + delta;
        streamState = { ...streamState, text: newText };
        // Auto-update preview panel during streaming
        const html = extractHtmlFromText(newText);
        if (html) setArtifactHtml(html);
      }
    });
    const unsubReplace = onMessage('streamReplace', (id, content) => {
      if (streamState.active && streamState.id === id) {
        streamState = { ...streamState, text: content || '' };
      }
    });
    const unsubReasoning = onMessage('reasoning', (content) => {
      if (streamState.active) {
        streamState = { ...streamState, reasoning: streamState.reasoning + content };
      }
    });
    const unsubImage = onMessage('imageEvent', (data) => {
      if (!data?.data_base64) return;
      const mime = data.mime || 'image/png';
      const value = data.data_base64.startsWith('data:')
        ? data.data_base64
        : `data:${mime};base64,${data.data_base64}`;
      imageStreamState = {
        src: value,
        mime,
        partial: !data.is_final,
        visible: true,
      };
      scrollToBottom();
    });
    const unsubEnd = onMessage('streamEnd', (id) => {
      if (streamState.id === id) {
        const html = extractHtmlFromText(streamState.text);
        if (html) setArtifactHtml(html);
        // Keep bubble visible as completed message
        streamState = { ...streamState, active: false, done: true };
      }
    });
    return () => { unsubStart(); unsubDelta(); unsubReplace(); unsubReasoning(); unsubImage(); unsubEnd(); };
  });
</script>

<div
  bind:this={chatBox}
  onscroll={handleChatScroll}
  class="chat-container overflow-y-auto surface-card rounded-xl p-4 flex-grow flex flex-col gap-3"
>
  {#each messages as msg, i (i)}
    <Message {msg} {roomId} />
  {/each}
  {#if (streamState.active || streamState.done) && (streamState.text || streamState.reasoning)}
    <div class="p-3 rounded-lg max-w-[85%] role-assistant shadow-sm msg-anim" class:opacity-60={streamState.done}>
      <strong>{t('assistant')}:</strong>
      {#if streamState.reasoning}
        <pre class="mt-1 whitespace-pre-wrap font-mono text-xs" style="opacity:0.55;">{streamReasoningTail}</pre>
      {/if}
      {#if streamState.text}
        <pre class="mt-1 whitespace-pre-wrap font-mono text-sm">{streamState.text}</pre>
      {/if}
    </div>
  {/if}
  {#if imageStreamState.visible}
    <div class="p-3 rounded-lg max-w-[85%] role-assistant shadow-sm image-stream-bubble" class:opacity-60={imageStreamState.partial}>
      <strong>{imageStreamState.partial ? `${t('image')} ${t('preview')}:` : `${t('image')}:`}</strong>
      <img src={imageStreamState.src} alt="Generated preview" class="image-stream-preview" />
    </div>
  {/if}
</div>

<style>
  .chat-container { min-height: 0; }
  .chat-container::-webkit-scrollbar { width: 6px; }
  .chat-container::-webkit-scrollbar-track { background: transparent; }
  .chat-container::-webkit-scrollbar-thumb { background: var(--text-muted); border-radius: 3px; }
  .opacity-60 { opacity: 0.6; }
  .image-stream-bubble { background: var(--surface); }
  .image-stream-preview { display: block; max-width: min(100%, 640px); max-height: 60vh; margin-top: 0.5rem; border-radius: 0.5rem; object-fit: contain; }
</style>
