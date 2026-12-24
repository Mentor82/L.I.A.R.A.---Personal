import { mergeNoteTags } from '../utils/noteFilters';

export default function NoteTagInput({ tags, setFormData, tagInput, setTagInput }) {
  const handleAddTag = () => {
    setFormData(data => ({ ...data, tags: mergeNoteTags(data.tags, tagInput) }));
    setTagInput('');
  };

  const handleRemoveTag = (tag) => {
    setFormData(data => ({ ...data, tags: data.tags.filter(t => t !== tag) }));
  };

  return (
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
      {tags.length > 0 && (
        <div className="tags-display">
          {tags.map(tag => (
            <span key={tag} className="tag">
              {tag}
              <button type="button" onClick={() => handleRemoveTag(tag)}>×</button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
