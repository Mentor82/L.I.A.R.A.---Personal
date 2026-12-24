import { sessionFetch } from './sessionFetch.js';
/**
 * Chat Persistence Service
 * 
 * Manages chat sessions and messages in the database
 */

const API_BASE = '/api'

/**
 * Get all chat sessions for current user
 */
export async function getChatSessions() {
  const response = await sessionFetch(`${API_BASE}/chat/sessions`)
  
  if (!response.ok) {
    throw new Error('Failed to fetch chat sessions')
  }
  
  return await response.json()
}

/**
 * Create a new chat session
 */
export async function createChatSession(title = 'Neue Konversation') {
  const response = await sessionFetch(`${API_BASE}/chat/sessions`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ title })
  })

  if (!response.ok) {
    throw new Error('Failed to create chat session')
  }
  
  return await response.json()
}

/**
 * Get all messages for a session
 */
export async function getSessionMessages(sessionId) {
  const response = await sessionFetch(`${API_BASE}/chat/sessions/${sessionId}/messages`)
  
  if (!response.ok) {
    throw new Error('Failed to fetch messages')
  }

  return await response.json()
}

/**
 * Toggle a single item's done-state on a persisted assistant message's
 * <tasks> checklist.
 */
export async function updateMessageTaskItem(messageId, itemId, done) {
  const response = await sessionFetch(`${API_BASE}/chat/messages/${messageId}/tasks`, {
    method: 'PATCH',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ item_id: itemId, done })
  })

  if (!response.ok) {
    throw new Error('Failed to update task item')
  }

  return await response.json()
}

/**
 * Delete a chat session
 */
export async function deleteChatSession(sessionId) {
  const response = await sessionFetch(`${API_BASE}/chat/sessions/${sessionId}`, {
    method: 'DELETE',
  })
  
  if (!response.ok) {
    throw new Error('Failed to delete session')
  }
  
  return await response.json()
}

/**
 * Update session title
 */
export async function updateSessionTitle(sessionId, title) {
  const response = await sessionFetch(`${API_BASE}/chat/sessions/${sessionId}`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json'
    },
    body: JSON.stringify({ title })
  })
  
  if (!response.ok) {
    throw new Error('Failed to update session title')
  }
  
  return await response.json()
}

export async function searchChatHistory(query, signal) {
  const response = await sessionFetch('/api/chat/sessions/search', {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query })
  })
  if (!response.ok) throw new Error('Verlaufssuche fehlgeschlagen')
  return response.json()
}
