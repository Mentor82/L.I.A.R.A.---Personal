import { moodLabel, interactionLabel } from '../utils/moodLabels';
import { useState, useEffect, useCallback, useRef } from 'react';
import { moodAPI } from '../services/api';
import './MoodDashboard.css';

const MOOD_EMOJI = {
  neutral: '😌',
  energetic: '⚡',
  calm: '🌙',
  supportive: '💜',
  focused: '🎯',
  playful: '🎨',
};

const MOOD_COLORS = {
  neutral: { primary: '#9CA3AF', gradient: 'linear-gradient(135deg, #9CA3AF 0%, #6B7280 100%)' },
  energetic: { primary: '#F59E0B', gradient: 'linear-gradient(135deg, #F59E0B 0%, #DC2626 100%)' },
  calm: { primary: '#3B82F6', gradient: 'linear-gradient(135deg, #3B82F6 0%, #1D4ED8 100%)' },
  supportive: { primary: '#8B5CF6', gradient: 'linear-gradient(135deg, #8B5CF6 0%, #6D28D9 100%)' },
  focused: { primary: '#10B981', gradient: 'linear-gradient(135deg, #10B981 0%, #059669 100%)' },
  playful: { primary: '#EC4899', gradient: 'linear-gradient(135deg, #EC4899 0%, #BE185D 100%)' },
};

const TRAIT_ICONS = {
  warm: '🔥',
  playful: '🎭',
  analytical: '🧠',
  calm: '🌊',
};

function MoodDashboard() {
  const [moodStatus, setMoodStatus] = useState(null);
  const [moodHistory, setMoodHistory] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [resetting, setResetting] = useState(false);

  const revision = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++revision.current;
    try {
      const [status, history] = await Promise.all([moodAPI.getStatus(), moodAPI.getHistory(10)]);
      if (request !== revision.current) return;
      setMoodStatus(status);
      setMoodHistory([...(history.history || [])].reverse());
      setError(null);
    } catch {
      if (request === revision.current) setError('Die Stimmung konnte nicht geladen werden.');
    } finally {
      if (request === revision.current) setLoading(false);
    }
  }, []);

  const handleReset = async () => {
    if (!confirm('LIARAs Stimmung zurücksetzen? Der Verlauf bleibt erhalten.')) return;
    
    try {
      setResetting(true);
      await moodAPI.reset();
      await refresh();
    } catch (err) {
      alert('Fehler beim Reset: ' + err.message);
    } finally {
      setResetting(false);
    }
  };

  useEffect(() => {
    refresh();
    const interval = setInterval(refresh, 10000);
    return () => {
      revision.current += 1;
      clearInterval(interval);
    };
  }, [refresh]);

  if (loading && !moodStatus) {
    return (
      <div className="mood-dashboard loading">
        <div className="loading-spinner"></div>
        <p>Lade Stimmung...</p>
      </div>
    );
  }

  if (error) {
    return (
      <div className="mood-dashboard error">
        <p>{error}</p>
        <button onClick={refresh}>Erneut versuchen</button>
      </div>
    );
  }

  const currentMood = moodStatus?.current_mood || 'neutral';
  const intensity = moodStatus?.intensity || 0;
  const traitModifiers = moodStatus?.trait_modifiers || {};
  const moodColor = MOOD_COLORS[currentMood] || MOOD_COLORS.neutral;

  return (
    <div className="mood-dashboard">
      {/* Header */}
      <div className="mood-header">
        <h2>🌙 LIARAs Stimmung</h2>
        <div className="mood-actions">
          <button onClick={refresh} className="btn-refresh" title="Aktualisieren">
            🔄
          </button>
          <button 
            onClick={handleReset} 
            className="btn-reset" 
            disabled={resetting}
            title="Stimmung zurücksetzen"
          >
            {resetting ? '⏳' : '↺'} Reset
          </button>
        </div>
      </div>

      <p>Hier siehst du, wie LIARA auf deine Nachrichten reagiert. Die Anzeige beim Tippen schätzt den Ton deines Entwurfs ein.</p>

      {/* Current Mood Card */}
      <div 
        className="mood-current-card"
        style={{ 
          background: moodColor.gradient,
          boxShadow: `0 8px 32px ${moodColor.primary}40`
        }}
      >
        <div className="mood-emoji-large">{MOOD_EMOJI[currentMood]}</div>
        <div className="mood-info">
          <h3 className="mood-name">{moodLabel(currentMood)}</h3>
          <div className="mood-metrics">
            <div className="metric">
              <span className="metric-label">Intensität</span>
              <span className="metric-value">{Math.round(intensity * 100)}%</span>
            </div>
            <div className="metric">
              <span className="metric-label">Auslöser</span>
              <span className="metric-value">{interactionLabel(moodStatus?.last_interaction)}</span>
            </div>
          </div>
        </div>
      </div>

      {/* Trait Modifiers with Animation */}
      <div className="traits-section">
        <h3>Antwortstil</h3>
        <div className="traits-grid">
          {Object.entries(traitModifiers).map(([trait, value]) => {
            const percentage = Math.round(value * 100);
            return (
              <div key={trait} className="trait-item">
                <div className="trait-header">
                  <span className="trait-icon">{TRAIT_ICONS[trait] || '✨'}</span>
                  <span className="trait-name">{({ warm: 'Wärme', playful: 'Verspieltheit', analytical: 'Analyse', calm: 'Ruhe' })[trait] || trait}</span>
                  <span className="trait-percentage">{percentage}%</span>
                </div>
                <div className="trait-bar">
                  <div 
                    className="trait-bar-fill"
                    style={{ 
                      width: `${percentage}%`,
                      background: moodColor.gradient,
                      animation: 'fillBar 1s ease-out'
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Mood History Minigraph */}
      <div className="history-section">
        <h3>Verlauf · neueste rechts</h3>
        {moodHistory.length > 0 ? (
          <div className="history-graph">
            {moodHistory.map((entry, index) => (
              <div 
                key={index} 
                className="history-bar"
                style={{
                  height: `${entry.intensity * 100}%`,
                  background: MOOD_COLORS[entry.mood]?.gradient || '#666',
                  opacity: 1 - (moodHistory.length - index - 1) * 0.05
                }}
                title={`${moodLabel(entry.mood)} · ${interactionLabel(entry.interaction_type)} · ${Math.round(entry.intensity * 100)}% (${new Date(entry.timestamp).toLocaleTimeString()})`}
              >
                <span className="history-emoji">{MOOD_EMOJI[entry.mood]}</span>
              </div>
            ))}
          </div>
        ) : (
          <p className="no-history">Noch kein Verlauf verfügbar</p>
        )}
      </div>

      {/* Stats Footer */}
      <div className="mood-stats">
        <div className="stat-item">
          <span className="stat-label">Einträge im Verlauf</span>
          <span className="stat-value">{moodStatus?.history_size || 0}</span>
        </div>
        <div className="stat-item">
          <span className="stat-label">Letzte Aktualisierung</span>
          <span className="stat-value">{moodStatus?.last_update ? new Date(moodStatus.last_update).toLocaleString("de-DE") : "–"}</span>
        </div>
      </div>
    </div>
  );
}

export default MoodDashboard;
