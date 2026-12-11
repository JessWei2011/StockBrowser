import React, { useState, useEffect, useRef } from 'react';
import type { StockPosition, QuoteState } from '../types';

interface StockCodeComboboxProps {
  value: string;
  onChange: (code: string) => void;
  onSelectHolding?: (position: StockPosition) => void;
  positions: StockPosition[];
  quotes: Record<string, QuoteState>;
  placeholder?: string;
}

export const StockCodeCombobox: React.FC<StockCodeComboboxProps> = ({
  value,
  onChange,
  onSelectHolding,
  positions,
  quotes,
  placeholder = '輸入股號或點右側選擇持股',
}) => {
  const [isOpen, setIsOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const holdingPositions = positions.filter((p) => p.quantity > 0);

  useEffect(() => {
    if (!isOpen) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setIsOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setIsOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen]);

  const handleSelect = (pos: StockPosition) => {
    const code = pos.code.toUpperCase();
    onChange(code);
    onSelectHolding?.(pos);
    setIsOpen(false);
  };

  return (
    <div className="stock-combobox" ref={containerRef}>
      <input
        type="text"
        className="form-input stock-combobox-input"
        placeholder={placeholder}
        value={value}
        onChange={(e) => onChange(e.target.value.toUpperCase())}
      />
      <button
        type="button"
        className={`btn-stock-dropdown ${isOpen ? 'is-open' : ''}`}
        title="從現有持股快速選取"
        aria-label="展開現有持股清單"
        aria-expanded={isOpen}
        onClick={() => setIsOpen((prev) => !prev)}
      >
        <span className="dropdown-caret">▾</span>
      </button>
      {isOpen && (
        <div className="stock-dropdown-menu" role="listbox">
          {holdingPositions.length === 0 ? (
            <div className="stock-dropdown-empty">目前無現有持股，請直接輸入股號</div>
          ) : (
            holdingPositions.map((pos) => {
              const displayName = pos.name || quotes[pos.code]?.name || '';
              const isSelected = pos.code.toUpperCase() === value.trim().toUpperCase();
              return (
                <button
                  key={pos.code}
                  type="button"
                  role="option"
                  aria-selected={isSelected}
                  className={`stock-dropdown-item ${isSelected ? 'is-selected' : ''}`}
                  onClick={() => handleSelect(pos)}
                >
                  <span className="stock-dropdown-left">
                    <span className="stock-dropdown-code">{pos.code}</span>
                    {displayName && <span className="stock-dropdown-name">{displayName}</span>}
                  </span>
                  <span className="stock-dropdown-qty">
                    {Math.round(pos.quantity).toLocaleString()} 股
                  </span>
                </button>
              );
            })
          )}
        </div>
      )}
    </div>
  );
};
