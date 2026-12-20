import React, { useMemo, useState, useEffect, useRef } from 'react';
import { cleanNoteHtml } from '../utils/noteHtml';
import { mergeNoteTags, loadNotes, buildCategoryTree, filterNotesByCategory, stripHtml } from '../utils/noteFilters';
import { useNavigate } from 'react-router-dom';
import { notesAPI, moodAPI } from '../services/api';
import LexicalEditor from './LexicalEditor';
import './NotesFileManager.css';
import './NotesModals.css';

const NotesFileManager = () => {
  const navigate = useNavigate();
  const [notes, setNotes] = useState([]);
  const [selectedCategory, setSelectedCategory] = useState('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [showModal, setShowModal] = useState(false);
  const dialogRef = useRef(null);
  const [validateForm, setValidateForm] = useState(false);
  const [saveError, setSaveError] = useState('');
  const [modalMode, setModalMode] = useState('create');
  const [formData, setFormData] = useState({
    title: '',
    content: '',
    category: '',
    subcategory: '',
    tags: []
  });
  const [tagInput, setTagInput] = useState('');
  const [editingId, setEditingId] = useState(null);
  const [expandedCategories, setExpandedCategories] = useState(new Set(['all']));
  const [mood, setMood] = useState(null);
  const [viewNote, setViewNote] = useState(null);
  const [sortBy, setSortBy] = useState('date-desc'); // date-desc, date-asc, title-asc, category
  const [showPinnedOnly, setShowPinnedOnly] = useState(false);
  const [showArchivedOnly, setShowArchivedOnly] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [noteToDelete, setNoteToDelete] = useState(null);

  const [errorMessage, setErrorMessage] = useState('');
  const pendingRequest = useRef(null);

  useEffect(() => {
    fetchNotes();
    fetchMood();
    return () => pendingRequest.current?.abort();
  }, []);

  const categories = useMemo(() => buildCategoryTree(notes), [notes]);
  const filteredNotes = useMemo(() => filterNotesByCategory(notes, {
    selectedCategory, sortBy, showPinnedOnly, showArchivedOnly, searchQuery
  }), [notes, selectedCategory, sortBy, showPinnedOnly, showArchivedOnly, searchQuery]);

  const fetchNotes = async () => {
    pendingRequest.current?.abort();
    const controller = new AbortController();
    pendingRequest.current = controller;
    setErrorMessage('');
    try {
      const result = await loadNotes(params => notesAPI.getAll(params, controller));
      if (!controller.signal.aborted) setNotes(result);
    } catch {
      if (!controller.signal.aborted) setErrorMessage('Notizen konnten nicht geladen werden.');
    }
  };

  const fetchMood = async () => {
    try {
      const data = await moodAPI.getStatus();
      setMood(data);
    } catch (error) {
      console.error('Error fetching mood:', error);
    }
  };

  const toggleCategory = (path) => {
    const newExpanded = new Set(expandedCategories);
    if (newExpanded.has(path)) {
      newExpanded.delete(path);
    } else {
      newExpanded.add(path);
    }
    setExpandedCategories(newExpanded);
  };

  const renderCategoryTree = (categoryList, level = 0) => {
    return categoryList.map(category => {
      const isExpanded = expandedCategories.has(category.path);
      const isSelected = selectedCategory === category.path;
      const hasChildren = category.children && category.children.length > 0;
      const noteCount = notes.filter(n => 
        n.category === category.path || n.category?.startsWith(category.path + '/')
      ).length;

      return (
        <div key={category.path} className="category-item">
          <div
            className={`category-label ${isSelected ? 'selected' : ''}`}
            style={{ paddingLeft: `${level * 20 + 10}px` }}
            onClick={() => setSelectedCategory(category.path)}
          >
            {hasChildren && (
              <span
                className="category-toggle"
                onClick={(e) => {
                  e.stopPropagation();
                  toggleCategory(category.path);
                }}
              >
                {isExpanded ? '▼' : '▶'}
              </span>
            )}
            <span className="category-icon">📁</span>
            <span className="category-name">{category.name}</span>
            <span className="category-count">{noteCount}</span>
          </div>
          {hasChildren && isExpanded && (
            <div className="category-children">
              {renderCategoryTree(category.children, level + 1)}
            </div>
          )}
        </div>
      );
    });
  };

  useEffect(() => {
    if (!showModal) return;
    const dialog = dialogRef.current;
    dialog.showModal();
    dialog.querySelector('input').focus();
    return () => dialog.close();
  }, [showModal]);

  const openEditor = () => {
    setTagInput('');
    setValidateForm(false);
    setSaveError('');
    setShowModal(true);
  };

  const handleCreateNote = () => {
    setModalMode('create');
    setFormData({
      title: '',
      content: '',
      category: selectedCategory !== 'all' ? selectedCategory : '',
      subcategory: '',
      tags: []
    });
    openEditor();
  };

  const handleEditNote = (note) => {
    setModalMode('edit');
    setEditingId(note.id);
    const categoryParts = note.category ? note.category.split('/') : [];
    const mainCategory = categoryParts.slice(0, -1).join('/') || note.category || '';
    const subcategory = categoryParts.length > 1 ? categoryParts[categoryParts.length - 1] : '';

    setFormData({
      title: note.title || '',
      content: note.content || '',
      category: mainCategory,
      subcategory: subcategory,
      tags: note.tags || []
    });
    openEditor();
  };

  const handleAddTag = () => {
    setFormData(data => ({ ...data, tags: mergeNoteTags(data.tags, tagInput) }));
    setTagInput('');
  };

  const handleRemoveTag = (tag) => {
    setFormData({ ...formData, tags: formData.tags.filter(t => t !== tag) });
  };

  const openOriginChat = (sessionId) => {
    // Chat.jsx's own mount-time session restore already reads this exact
    // key - setting it before navigating reuses that existing mechanism
    // instead of building a second, parallel deep-link path.
    localStorage.setItem('liara_active_session', String(sessionId));
    navigate('/chat');
  };

  const handleDeleteNote = (note) => {
    setNoteToDelete(note);
  };

  const confirmDeleteNote = async () => {
    if (!noteToDelete) return;
    try {
      await notesAPI.delete(noteToDelete.id);
      fetchNotes();
    } catch {
      setErrorMessage('Die Notiz konnte nicht gelöscht werden.');
    } finally {
      setNoteToDelete(null);
    }
  };

  const handleArchiveNote = async (note) => {
    try {
      await notesAPI.update(note.id, { is_archived: !note.is_archived });
      fetchNotes();
    } catch {
      setErrorMessage('Die Notiz konnte nicht aktualisiert werden.');
    }
  };

  const handlePinNote = async (note) => {
    try {
      await notesAPI.update(note.id, { is_pinned: !note.is_pinned });
      fetchNotes();
    } catch {
      setErrorMessage('Die Notiz konnte nicht aktualisiert werden.');
    }
  };

  const category = [formData.category, formData.subcategory].join('/')
    .split('/').map(part => part.trim()).filter(Boolean).join('/');
  const title = formData.title.trim();
  const validate = () => {
    if (!title) return 'Bitte gib einen Titel ein.';
    if (!stripHtml(cleanNoteHtml(formData.content))) return 'Bitte gib einen Inhalt ein.';
    if (category.length > 100) return 'Die Kategorie darf höchstens 100 Zeichen enthalten.';
    return '';
  };
  const formError = validateForm && validate();

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (isSubmitting) return;
    setSaveError('');
    if (validate()) {
      setValidateForm(true);
      return;
    }
    const content = cleanNoteHtml(formData.content);
    const noteData = {
      title, content, category: category || null,
      tags: mergeNoteTags(formData.tags, tagInput)
    };

    setIsSubmitting(true);
    try {
      if (modalMode === 'create') {
        await notesAPI.create(noteData);
      } else {
        await notesAPI.update(editingId, noteData);
      }
      setShowModal(false);
      fetchNotes();
    } catch {
      setSaveError('Die Notiz konnte nicht gespeichert werden.');
    } finally {
      setIsSubmitting(false);
    }
  };

  const truncateContent = (html, maxLength = 120) => {
    if (!html) return '';

    let text = stripHtml(html);

    // If short enough, return as is
    if (text.length <= maxLength) {
      return text;
    }
    
    // Trim to maxLength and find last word boundary
    let trimmed = text.substring(0, maxLength);
    const lastSpace = trimmed.lastIndexOf(' ');
    
    // Cut at word boundary if found within reasonable distance
    if (lastSpace > maxLength * 0.8) {
      trimmed = trimmed.substring(0, lastSpace);
    }
    
    return trimmed + '…';
  };

  const getMoodEmoji = () => {
    if (!mood) return '😐';
    const score = mood.mood_score || 0;
    if (score >= 0.6) return '😊';
    if (score >= 0.2) return '🙂';
    if (score >= -0.2) return '😐';
    if (score >= -0.6) return '😕';
    return '😞';
  };

  const getMoodColor = () => {
    if (!mood) return '#6c757d';
    const score = mood.mood_score || 0;
    if (score >= 0.6) return '#28a745';
    if (score >= 0.2) return '#20c997';
    if (score >= -0.2) return '#ffc107';
    if (score >= -0.6) return '#fd7e14';
    return '#dc3545';
  };

  return (
    <div className="notes-file-manager">
      <div className="file-manager-header">
        <div className="header-left">
          <h2>📝 Notizen</h2>
          <div className="mood-indicator" style={{ backgroundColor: getMoodColor() }}>
            <span className="mood-emoji">{getMoodEmoji()}</span>
            {mood && (
              <span className="mood-text">
                {mood.dominant_emotion || 'Neutral'}
              </span>
            )}
          </div>
        </div>
        <button className="btn-create" onClick={handleCreateNote}>
          + Neue Notiz
        </button>
      </div>

      <div className="file-manager-layout">
        <div className="sidebar">
          <div className="sidebar-header">
            <h3>Kategorien</h3>
          </div>
          <div className="category-tree">
            <div
              className={`category-label ${selectedCategory === 'all' ? 'selected' : ''}`}
              onClick={() => setSelectedCategory('all')}
            >
              <span className="category-icon">📚</span>
              <span className="category-name">Alle Notizen</span>
              <span className="category-count">{notes.length}</span>
            </div>
            {renderCategoryTree(categories)}
          </div>
        </div>

        <div className="main-content">
          {!showModal && errorMessage && <p role="alert">{errorMessage}</p>}
          <div className="content-header">
            <div className="header-left">
              <h3>
                {selectedCategory === 'all' 
                  ? 'Alle Notizen' 
                  : selectedCategory}
              </h3>
              <span className="note-count">
                {filteredNotes.length} {filteredNotes.length === 1 ? 'Notiz' : 'Notizen'}
              </span>
            </div>
            <div className="header-controls">
              <div className="notes-search-box">
                <input
                  type="text"
                  className="notes-search-input"
                  placeholder="🔍 Titel, Inhalt oder Tag durchsuchen..."
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                />
                {searchQuery && (
                  <button
                    className="notes-search-clear"
                    onClick={() => setSearchQuery('')}
                    title="Suche zurücksetzen"
                  >
                    ✕
                  </button>
                )}
              </div>
              <select
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value)}
                className="sort-select"
              >
                <option value="date-desc">Neueste zuerst</option>
                <option value="date-asc">Älteste zuerst</option>
                <option value="title-asc">Titel A-Z</option>
                <option value="category">Nach Kategorie</option>
              </select>
              <button 
                className={`filter-btn ${showPinnedOnly ? 'active' : ''}`}
                onClick={() => setShowPinnedOnly(!showPinnedOnly)}
                title="Nur angepinnte"
              >
                📌
              </button>
              <button 
                className={`filter-btn ${showArchivedOnly ? 'active' : ''}`}
                onClick={() => setShowArchivedOnly(!showArchivedOnly)}
                title="Nur archivierte"
              >
                📦
              </button>
            </div>
          </div>

          <div className="notes-grid">
            {filteredNotes.map(note => (
              <div key={note.id} className={`note-card ${note.is_pinned ? 'pinned' : ''}`}>
                {note.is_pinned && (
                  <div className="pin-indicator">📌</div>
                )}
                <div className="note-card-header">
                  <h4 className="note-title" onClick={() => setViewNote(note)}>
                    {note.title}
                  </h4>
                  <div className="note-actions">
                    <button
                      className="action-btn primary"
                      onClick={() => setViewNote(note)}
                      title="Vorschau"
                    >
                      👁️
                    </button>
                    <button
                      className="action-btn"
                      onClick={() => handleEditNote(note)}
                      title="Bearbeiten"
                    >
                      ✏️
                    </button>
                    <div className="action-separator"></div>
                    <button
                      className={`action-btn ${note.is_pinned ? 'active' : ''}`}
                      onClick={() => handlePinNote(note)}
                      title={note.is_pinned ? 'Loslösen' : 'Anheften'}
                    >
                      📌
                    </button>
                    <button
                      className="action-btn"
                      onClick={() => handleArchiveNote(note)}
                      title="Archivieren"
                    >
                      📦
                    </button>
                    <button
                      className="action-btn delete"
                      onClick={() => handleDeleteNote(note)}
                      title="Löschen"
                    >
                      🗑️
                    </button>
                  </div>
                </div>
                <div className="note-card-content">
                  <div className="note-preview">
                    {truncateContent(note.content || '', 120)}
                  </div>
                  {note.tags && note.tags.length > 0 && (
                    <div className="note-card-tags">
                      {note.tags.map(tag => (
                        <span
                          key={tag}
                          className="note-tag-chip"
                          onClick={() => setSearchQuery(tag)}
                          title={`Nach "${tag}" filtern`}
                        >
                          🏷️ {tag}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <div className="note-card-footer">
                  <span className="note-category">
                    📁 {note.category || 'Unkategorisiert'}
                  </span>
                  <span className="note-separator">·</span>
                  <span className="note-date">
                    {new Date(note.updated_at || note.created_at).toLocaleDateString('de-DE')}
                  </span>
                  {note.session_id && (
                    <>
                      <span className="note-separator">·</span>
                      <button
                        className="note-origin-chat-link"
                        onClick={() => openOriginChat(note.session_id)}
                        title="Zum Chat, aus dem diese Notiz entstanden ist"
                      >
                        💬 Ursprungschat
                      </button>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>

          {filteredNotes.length === 0 && (
            <div className="empty-state">
              <p>Keine Notizen in dieser Kategorie</p>
              <button className="btn-create" onClick={handleCreateNote}>
                Erste Notiz erstellen
              </button>
            </div>
          )}
        </div>
      </div>

      {showModal && (
        <dialog
          ref={dialogRef}
          className="note-editor-dialog"
          aria-labelledby="note-editor-title"
          onCancel={event => {
            event.preventDefault();
            if (!isSubmitting) setShowModal(false);
          }}
          onClick={event => {
            if (event.target === event.currentTarget && !isSubmitting) setShowModal(false);
          }}
        >
          <div className="modal-header">
            <h3 id="note-editor-title">{modalMode === 'create' ? 'Neue Notiz' : 'Notiz bearbeiten'}</h3>
            <button type="button" className="modal-close" aria-label="Schließen"
              disabled={isSubmitting} onClick={() => setShowModal(false)}>×</button>
          </div>
          <form onSubmit={handleSubmit} noValidate>
            <div className="note-editor-fields">
              <div className="form-group">
                <label>Titel</label>
                <input
                  type="text"
                  maxLength={255}
                  value={formData.title}
                  onChange={(e) => setFormData({...formData, title: e.target.value})}
                  placeholder="Notiz-Titel eingeben..."
                  required
                />
              </div>

              <div className="note-editor-category">
                <div className="form-group">
                  <label>Kategorie</label>
                  <input list="note-categories" value={formData.category}
                    onChange={e => setFormData({...formData, category: e.target.value})}
                    placeholder="Keine Kategorie" />
                  <datalist id="note-categories">
                    {[...new Set(notes.map(note => note.category).filter(Boolean))].map(path => (
                      <option key={path} value={path} />
                    ))}
                  </datalist>
                </div>

                <div className="form-group">
                  <label>Unterkategorie (optional)</label>
                  <input
                    type="text"
                    value={formData.subcategory}
                    onChange={(e) => setFormData({...formData, subcategory: e.target.value})}
                    placeholder="z.B. 'Meeting' oder 'Ideen'"
                  />
                </div>
              </div>

              <div className="form-group">
                <label>Tags (optional)</label>
                <div className="tag-input-group">
                  <input
                    type="text"
                    value={tagInput}
                    onChange={(e) => setTagInput(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); handleAddTag(); } }}
                    placeholder="Tag eingeben und Enter drücken..."
                  />
                  <button type="button" onClick={handleAddTag} className="add-tag-btn">+</button>
                </div>
                {formData.tags.length > 0 && (
                  <div className="tags-display">
                    {formData.tags.map(tag => (
                      <span key={tag} className="tag">
                        {tag}
                        <button type="button" onClick={() => handleRemoveTag(tag)}>×</button>
                      </span>
                    ))}
                  </div>
                )}
              </div>

              <div className="form-group">
                <label>Inhalt</label>
                <LexicalEditor
                  value={formData.content || ''}
                  onChange={(html) => setFormData(data => ({...data, content: html}))}
                  placeholder="Notiz-Inhalt eingeben..."
                />
              </div>
            </div>
            <div className="note-editor-actions">
              {(formError || saveError) && <p role="alert">{formError || saveError}</p>}
              <button type="button" className="btn-cancel" onClick={() => setShowModal(false)} disabled={isSubmitting}>
                Abbrechen
              </button>
              <button type="submit" className="btn-save" disabled={isSubmitting}>
                {isSubmitting
                  ? (modalMode === 'create' ? 'Erstelle...' : 'Speichere...')
                  : (modalMode === 'create' ? 'Erstellen' : 'Speichern')}
              </button>
            </div>
          </form>
        </dialog>
      )}

      {/* View Note Modal */}
      {viewNote && (
        <div className="modal-overlay" onClick={() => setViewNote(null)}>
          <div className="modal-content view-modal" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3>{viewNote.title}</h3>
              <div style={{ display: 'flex', gap: '0.5rem' }}>
                <button className="btn-edit" onClick={() => {
                  setViewNote(null);
                  handleEditNote(viewNote);
                }}>
                  ✏️ Bearbeiten
                </button>
                <button className="modal-close" onClick={() => setViewNote(null)}>
                  ×
                </button>
              </div>
            </div>
            <div className="view-content">
              <div 
                className="view-html-content"
                dangerouslySetInnerHTML={{ __html: cleanNoteHtml(viewNote.content) || 'Kein Inhalt' }}
              />
              <div className="view-meta">
                {viewNote.category && (
                  <div className="view-category">
                    📁 <strong>Kategorie:</strong> {viewNote.category}
                  </div>
                )}
                {viewNote.tags && viewNote.tags.length > 0 && (
                  <div className="view-tags">
                    🏷️ <strong>Tags:</strong> {viewNote.tags.join(', ')}
                  </div>
                )}
                <div className="view-dates">
                  <div>📅 <strong>Erstellt:</strong> {new Date(viewNote.created_at).toLocaleString('de-DE')}</div>
                  {viewNote.updated_at && (
                    <div>🔄 <strong>Aktualisiert:</strong> {new Date(viewNote.updated_at).toLocaleString('de-DE')}</div>
                  )}
                  {viewNote.session_id && (
                    <div>
                      💬 <button
                        className="note-origin-chat-link"
                        onClick={() => openOriginChat(viewNote.session_id)}
                      >
                        Ursprungschat öffnen
                      </button>
                    </div>
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* Delete Confirmation Modal - not window.confirm(), which some
          browsers silently suppress after repeated dialogs, leaving the
          delete button looking like it does nothing */}
      {noteToDelete && (
        <div className="modal-overlay" onClick={() => setNoteToDelete(null)}>
          <div className="modal-content" onClick={(e) => e.stopPropagation()}>
            <div className="modal-header">
              <h3>Notiz löschen?</h3>
              <button className="modal-close" onClick={() => setNoteToDelete(null)}>
                ×
              </button>
            </div>
            <div style={{ padding: '0 2rem 1.5rem' }}>
              <p>Möchtest du "<strong>{noteToDelete.title}</strong>" wirklich löschen?</p>
            </div>
            <div className="modal-actions" style={{ padding: '0 2rem 2rem' }}>
              <button type="button" className="btn-cancel" onClick={() => setNoteToDelete(null)}>
                Abbrechen
              </button>
              <button type="button" className="btn-danger" onClick={confirmDeleteNote}>
                Löschen
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default NotesFileManager;
