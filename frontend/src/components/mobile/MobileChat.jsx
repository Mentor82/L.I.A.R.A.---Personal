import { replyTarget, replyUpdate, syncInterruptedReply } from '../../utils/streamReply';
import { normalizeChatTask, chatTaskOptions, FALLBACK_CHAT_TASKS } from '../../utils/chatTasks';
import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { useViewMode } from '../../contexts/useViewMode';
import { chatAPI } from '../../services/api';
import { getChatSessions, createChatSession, getSessionMessages, deleteChatSession } from '../../services/chatService';
import { streamChatSSE } from '../../services/sseClient';
import { useConversation, useReadingPosition } from '../chat/useConversation';
import { Answer, Checklist, MessageActions, JumpToEnd } from '../chat/ChatControls';
import {
  AgentStepsBlock,
  WebSourcesBlock,
  ImageResultsBlock,
  WorkspaceProposalsBlock,
  WorkspaceArtifactsBlock
} from '../chat/ChatCards';
import liaraLogo from '../../assets/LIARA-LOGO.png';
import { compressAndFormatImage } from '../../utils/imageCompressor';
import {
  MobileThinkingBlock,
  MobileBubbleFooter,
  MobileDrawer,
  MobileTopBar
} from './MobileChatComponents';
import '../../styles/components/chat-cards.css';
import './MobileChat.css';

export default function MobileChat({ user, onLogout }) {
  const { t } = useTranslation();
  const { setViewMode } = useViewMode();
  const navigate = useNavigate();

  const [chatSessions, setChatSessions] = useState([]);
  const [activeSessionId, setActiveSessionId] = useState(null);
  const { message, setMessage, beginSend, history, handleTaskToggle, forget } =
    useConversation(user.id, activeSessionId, chatSessions, setChatSessions);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [modelPickerOpen, setModelPickerOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [models, setModels] = useState([]);
  const [selectedModel, setSelectedModel] = useState(() => {
    return normalizeChatTask(localStorage.getItem('liara_selected_model'));
  });

  const [attachedImage, setAttachedImage] = useState(null);
  const textareaRef = useRef(null);
  const fileInputRef = useRef(null);
  const abortControllerRef = useRef(null);

  const selected = useRef(false);

  // Load chat sessions from backend/DB on mount
  const loadSessions = useCallback(async () => {
    try {
      const dbSessions = await getChatSessions();
      if (selected.current) return;
      if (dbSessions && dbSessions.length > 0) {
        const sessions = dbSessions.map((s) => ({
          id: s.id,
          title: s.title,
          messages: [],
          timestamp: s.last_message_time || s.updated_at,
          messageCount: s.message_count || 0,
        }));
        setChatSessions(sessions);

        const savedId = localStorage.getItem('liara_active_session');
        const validActiveId = savedId && sessions.some((s) => s.id === parseInt(savedId, 10))
          ? parseInt(savedId, 10)
          : sessions[0].id;

        setActiveSessionId(validActiveId);
        localStorage.setItem('liara_active_session', validActiveId.toString());

        // Load messages for the active session
        try {
          const msgs = await getSessionMessages(validActiveId);
          setChatSessions((prev) =>
            prev.map((s) => (s.id === validActiveId && !s.messages.length ? { ...s, messages: msgs } : s))
          );
        } catch (msgErr) {
          console.warn('Could not load session messages:', msgErr);
        }
      }
    } catch (e) {
      console.warn('Could not load sessions from backend:', e);
    }
  }, []);

  // Load available models
  useEffect(() => {
    const fetchModels = async () => {
      try {
        const res = await chatAPI.getModels();
        if (res?.models && res.models.length > 0) {
          const tasks = chatTaskOptions(res.models);
          setModels(tasks);
          setSelectedModel(current => tasks.some(t => t.name === current) ? current : tasks[0].name);
        } else {
          setModels(FALLBACK_CHAT_TASKS);
        }
      } catch {
        setModels(FALLBACK_CHAT_TASKS);
      }
    };
    fetchModels();
    loadSessions();
  }, [loadSessions]);

  // Load messages when selecting a session
  const handleSelectSession = async (sessionId) => {
    selected.current = true;
    setAttachedImage(null);
    setActiveSessionId(sessionId);
    localStorage.setItem('liara_active_session', sessionId.toString());
    setDrawerOpen(false);

    const target = chatSessions.find((s) => s.id === sessionId);
    if (target && (!target.messages || target.messages.length === 0)) {
      try {
        const msgs = await getSessionMessages(sessionId);
        setChatSessions((prev) =>
          prev.map((s) => (s.id === sessionId && !s.messages.length ? { ...s, messages: msgs } : s))
        );
      } catch (err) {
        console.warn('Failed to load session messages:', err);
      }
    }
  };

  const activeSession = chatSessions.find((s) => s.id === activeSessionId) || chatSessions[0];
  const messages = activeSession?.messages || [];

  const scroll = useReadingPosition(activeSessionId, messages);

  // Handle textarea auto-grow
  const handleInputChange = (e) => {
    setMessage(e.target.value);
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
      textareaRef.current.style.height = `${Math.min(textareaRef.current.scrollHeight, 120)}px`;
    }
  };

  // Handle file & image selection
  const handleFileSelect = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;

    if (file.type.startsWith('image/') || file.name.match(/\.(jpg|jpeg|png|webp|heic|heif|bmp|gif)$/i)) {
      try {
        const compressed = await compressAndFormatImage(file, 1280, 0.82);
        setAttachedImage(compressed);
      } catch (err) {
        console.warn('Image compression fallback:', err);
        const reader = new FileReader();
        reader.onload = (ev) => {
          setAttachedImage({
            name: file.name,
            base64: ev.target.result,
            previewUrl: ev.target.result,
          });
        };
        reader.readAsDataURL(file);
      }
    } else {
      setMessage(message + ` [Datei: ${file.name}] `);
    }

    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const handlePaste = async (e) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i++) {
      if (items[i].type.indexOf('image') !== -1) {
        const file = items[i].getAsFile();
        if (file) {
          e.preventDefault();
          try {
            const compressed = await compressAndFormatImage(file, 1280, 0.82);
            setAttachedImage(compressed);
          } catch (err) {
            console.warn('Mobile paste image compression fallback:', err);
          }
          break;
        }
      }
    }
  };

  const handleNewChat = async () => {
    selected.current = true;
    setAttachedImage(null);
    try {
      const newSession = await createChatSession(t('mobile.newChat'));
      const sessionObj = {
        id: newSession.id,
        title: newSession.title || t('mobile.newChat'),
        messages: [],
        timestamp: new Date().toISOString(),
      };
      setChatSessions((prev) => [sessionObj, ...prev]);
      setActiveSessionId(newSession.id);
      localStorage.setItem('liara_active_session', newSession.id.toString());
    } catch {
      window.alert('Chat konnte nicht erstellt werden.');
    }
    setDrawerOpen(false);
  };

  const handleDeleteSession = async (sessionId, e) => {
    e.stopPropagation();
    try {
      await deleteChatSession(sessionId);
    } catch {
      window.alert('Chat konnte nicht gelöscht werden.');
      return;
    }
    forget(sessionId);
    const remaining = chatSessions.filter(s => s.id !== sessionId);
    setChatSessions(remaining);
    if (activeSessionId === sessionId) {
      if (remaining.length) await handleSelectSession(remaining[0].id);
      else setActiveSessionId(null);
    }
  };

  const handleSendMessage = async (e, override) => {
    e?.preventDefault();
    const trimmed = (override ?? message).trim();
    if ((!trimmed && !attachedImage) || generating || loading) return;

    selected.current = true;
    const textToSend = trimmed || (attachedImage ? 'Beschreibe dieses Bild und erkläre die Details.' : '');
    const imageToSend = attachedImage;
    setLoading(true);

    // Ensure we have an active session id
    let currSessionId = activeSessionId;
    if (!currSessionId) {
      try {
        const fresh = await createChatSession(t('mobile.newChat'));
        currSessionId = fresh.id;
        setActiveSessionId(currSessionId);
        localStorage.setItem('liara_active_session', currSessionId.toString());
        setChatSessions((prev) => [{ id: fresh.id, title: fresh.title, messages: [] }, ...prev]);
      } catch {
        setLoading(false);
        window.alert('Chat konnte nicht erstellt werden.');
        return;
      }
    }

    setAttachedImage(null);
    const finishDraft = override ? null : beginSend();
    scroll.follow();
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto';
    }

    const timestamp = new Date().toISOString();
    const userMessage = {
      role: 'user',
      content: textToSend,
      timestamp,
      image: imageToSend?.previewUrl,
    };

    const streamId = 'mobile-' + Date.now();
    let reply = {
      id: streamId,
      role: 'assistant',
      content: '',
      thinking: '',
      timestamp,
      model: normalizeChatTask(selectedModel),
      isStreaming: true,
    };

    const update = patch => {
      reply = { ...reply, ...patch };
      setChatSessions(replyUpdate(currSessionId, streamId, reply));
    };
    setChatSessions(prev => prev.map(s => s.id !== currSessionId ? s : {
      ...s, messages: [...s.messages, userMessage],
    }));
    update({});
    setGenerating(true);

    const controller = new AbortController();
    abortControllerRef.current = controller;

    try {
      await streamChatSSE(
        '/api/chat/stream',
        {
          message: textToSend,
          model: normalizeChatTask(selectedModel),
          session_id: currSessionId,
          ...(override ? replyTarget(messages.at(-1)) : {}),
          images: imageToSend ? [imageToSend.base64] : undefined,
        },
        {
          signal: controller.signal,
          onEvent: async (parsed) => {
            setLoading(false);
            switch (parsed.type) {
              case 'thinking': update({ thinking: reply.thinking + (parsed.text || '') }); break;
              case 'content': update({ content: reply.content + (parsed.text || '') }); break;
              case 'metadata':
                if (parsed.resumed_reply) setChatSessions(syncInterruptedReply(currSessionId, parsed.resumed_reply));
                update({ promptId: parsed.user_message_id, model: parsed.model || reply.model, mood: parsed.mood || reply.mood });
                break;
              case 'tasks': update({ tasks: parsed.items }); break;
              case 'agent_steps': update({ agentSteps: parsed.items }); break;
              case 'web_sources': update({ webSources: parsed.items }); break;
              case 'image_results': update({ imageResults: parsed.items }); break;
              case 'workspace_proposal': update({ workspaceProposals: [...(reply.workspaceProposals || []), parsed] }); break;
              case 'workspace_artifact': update({ workspaceArtifacts: [...(reply.workspaceArtifacts || []), parsed] }); break;
              case 'usage':
                update({ tokens: parsed.usage || {
                  in: parsed.tokens_in, think: parsed.tokens_think, out: parsed.tokens_out, total: parsed.tokens_total
                } });
                break;
              case 'done':
                if (parsed.usage) update({ tokens: parsed.usage });
                break;
              case 'persisted': update({ persisted: parsed.success, id: parsed.message_id || reply.id }); break;
            }
          },
        }
      );
      if (controller.signal.aborted) update({ failure: 'Anfrage abgebrochen.' });
    } catch (err) {
      update({ failure: err.name === 'AbortError' ? 'Anfrage abgebrochen.' : err.message || 'Verbindungsabbruch' });
    } finally {
      finishDraft?.(reply.persisted ?? !reply.failure);
      update({ isStreaming: false });
      setLoading(false);
      setGenerating(false);
      abortControllerRef.current = null;
    }
  };

  const handleStopGeneration = (event) => {
    event.preventDefault();
    abortControllerRef.current?.abort();
  };

  return (
    <div className="mobile-chat-app">
      <MobileTopBar
        onOpenDrawer={() => setDrawerOpen(true)}
        selectedModel={selectedModel}
        modelPickerOpen={modelPickerOpen}
        setModelPickerOpen={setModelPickerOpen}
        models={models}
        onSelectModel={(name) => {
          setSelectedModel(name);
          localStorage.setItem('liara_selected_model', name);
          setModelPickerOpen(false);
        }}
        onNewChat={handleNewChat}
        menuOpen={menuOpen}
        setMenuOpen={setMenuOpen}
        onSwitchDesktop={() => {
          setViewMode('desktop');
          setMenuOpen(false);
        }}
        onNavigateWorkspace={() => {
          navigate('/workspace');
          setMenuOpen(false);
        }}
        onNavigateConfig={() => {
          navigate('/config');
          setMenuOpen(false);
        }}
        onLogout={onLogout ? () => {
          onLogout();
          setMenuOpen(false);
        } : undefined}
        t={t}
      />

      <MobileDrawer
        isOpen={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onNewChat={handleNewChat}
        history={history}
        activeSessionId={activeSessionId}
        onSelectSession={id => { scroll.find(id, history.query); handleSelectSession(id); }}
        onDeleteSession={handleDeleteSession}
        t={t}
      />

      {/* Messages Feed */}
      <main className="mobile-chat-feed" {...scroll.feedProps}>
        {messages.length === 0 ? (
          <div className="mobile-chat-empty">
            <div className="mobile-empty-logo">
              <img src={liaraLogo} alt="LIARA" className="mobile-empty-logo-img" />
            </div>
            <h2>{t('mobile.welcomeTitle')}</h2>
            <p>{t('mobile.welcomeSubtitle')}</p>
          </div>
        ) : (
          messages.map((msg, index) => {
            const isUser = msg.role === 'user' || msg.sender === 'user';
            const text = msg.content || msg.text || '';
            return (
              <div key={activeSessionId + ':' + index} data-turn={index} className={`mobile-msg-row ${isUser ? 'user-row' : 'assistant-row'}`}>
                {!isUser && (
                  <div className="mobile-msg-avatar">
                    <img src={liaraLogo} alt="LIARA" className="mobile-avatar-img" />
                  </div>
                )}
                <div className={`mobile-msg-bubble ${isUser ? 'user-bubble' : 'assistant-bubble'}`}>
                  {/* User Uploaded Image Preview */}
                  {isUser && msg.image && (
                    <img src={msg.image} alt="Upload" className="mobile-user-msg-image" />
                  )}

                  {/* Thinking Process if present */}
                  {msg.thinking && (
                    <MobileThinkingBlock
                      thinking={msg.thinking}
                      isAnswering={Boolean(text)}
                      labelThinking={t('mobile.thinking')}
                      labelDone={t('mobile.thinking')}
                    />
                  )}

                  {!isUser && <Checklist msg={msg} toggle={handleTaskToggle} />}
                  {/* Message Content */}
                  {text ? (
                    <Answer content={text} sessionId={activeSessionId} collapse={!isUser && !msg.isStreaming} />
                  ) : msg.isStreaming || (loading && index === messages.length - 1) ? (
                    <div className="mobile-typing-indicator">
                      <span />
                      <span />
                      <span />
                    </div>
                  ) : null}

                  {/* Attached Action Cards */}
                  {msg.workspaceArtifacts && <WorkspaceArtifactsBlock artifacts={msg.workspaceArtifacts} />}
                  {msg.workspaceProposals && <WorkspaceProposalsBlock proposals={msg.workspaceProposals} />}
                  {msg.agentSteps && <AgentStepsBlock steps={msg.agentSteps} />}
                  {msg.webSources && <WebSourcesBlock sources={msg.webSources} />}
                  {msg.imageResults && <ImageResultsBlock images={msg.imageResults} />}

                  <MessageActions messages={messages} index={index} sessionId={activeSessionId}
                    draft={message} edit={setMessage} input={textareaRef}
                    busy={generating || loading || !!attachedImage} send={handleSendMessage} />
                  {/* Message Footer with Model & Tokens */}
                  {!isUser && (
                    <MobileBubbleFooter
                      model={msg.model}
                      mood={msg.mood}
                      tokens={msg.tokens}
                      content={text}
                      thinking={msg.thinking}
                    />
                  )}
                </div>
              </div>
            );
          })
        )}

      </main>
      <JumpToEnd scroll={scroll} />

      {/* Floating Bottom Input Pill (ChatGPT/Copilot Style) */}
      <footer className="mobile-bottom-bar">
        {attachedImage && (
          <div className="mobile-attachment-preview-bar">
            <img src={attachedImage.previewUrl} alt="Preview" className="mobile-preview-thumb" />
            <div className="mobile-preview-info">
              <span className="mobile-preview-name">{attachedImage.name}</span>
              <span className="mobile-preview-badge">📷 Qwen Vision Sensor</span>
            </div>
            <button
              type="button"
              className="mobile-preview-remove"
              onClick={() => setAttachedImage(null)}
              title="Entfernen"
            >
              ✕
            </button>
          </div>
        )}

        <form className="mobile-input-pill" onSubmit={handleSendMessage}>
          <button
            type="button"
            className="mobile-attach-btn"
            onClick={() => fileInputRef.current?.click()}
            title={t('mobile.uploadFile')}
          >
            📎
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept="image/*,.pdf,.txt,.py,.js,.json"
            style={{ display: 'none' }}
            onChange={handleFileSelect}
          />

          <textarea
            ref={textareaRef}
            rows={1}
            value={message}
            onChange={handleInputChange}
            onPaste={handlePaste}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                handleSendMessage();
              }
            }}
            placeholder={attachedImage ? 'Frage zum Bild eingeben...' : t('mobile.inputPlaceholder')}
            disabled={loading && !activeSessionId}
            className="mobile-textarea"
          />

          {generating || loading ? (
            <button
              key="stop" type="button"
              className="mobile-send-btn stop"
              onClick={handleStopGeneration}
              title={t('mobile.stop')}
            >
              ⏹
            </button>
          ) : (
            <button
              key="send" type="submit"
              disabled={!message.trim() && !attachedImage}
              className="mobile-send-btn send"
              title={t('chat.send')}
            >
              ▲
            </button>
          )}
        </form>
      </footer>
    </div>
  );
}
