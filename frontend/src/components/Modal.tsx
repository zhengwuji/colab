import React, { useEffect, useId, useRef } from 'react';
import { X } from 'lucide-react';

interface ModalProps {
  open: boolean;
  title: string;
  onClose: () => void;
  children: React.ReactNode;
  maxWidth?: string;
}

/**
 * Native <dialog> modal following Modern Web Guidance:
 * - Uses showModal() for built-in top-layer, inert page, focus containment, and Esc handling.
 * - Uses closedby="any" with pointerdown/pointerup fallback for light dismiss.
 * - No manual role="dialog" or aria-modal attributes.
 */
export const Modal: React.FC<ModalProps> = ({ open, title, onClose, children, maxWidth }) => {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const titleId = useId();

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    if (open && !el.open) {
      el.showModal();
    } else if (!open && el.open) {
      el.close();
    }
  }, [open]);

  useEffect(() => {
    const el = dialogRef.current;
    if (!el) return;
    const handleClose = () => {
      el.returnValue = '';
      onClose();
    };
    el.addEventListener('close', handleClose);

    // Fallback for browsers without closedby="any"
    let pressedOutside = false;
    const isOutside = (e: PointerEvent) => {
      const r = el.getBoundingClientRect();
      return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
    };
    const onDown = (e: PointerEvent) => {
      pressedOutside = isOutside(e);
    };
    const onUp = (e: PointerEvent) => {
      if (pressedOutside && isOutside(e) && el.open) {
        el.close();
      }
    };
    if (!('closedBy' in HTMLDialogElement.prototype)) {
      el.addEventListener('pointerdown', onDown);
      el.addEventListener('pointerup', onUp);
    }
    return () => {
      el.removeEventListener('close', handleClose);
      el.removeEventListener('pointerdown', onDown);
      el.removeEventListener('pointerup', onUp);
    };
  }, [onClose]);

  return (
    <dialog
      ref={dialogRef}
      className="app-dialog"
      aria-labelledby={titleId}
      style={maxWidth ? { maxWidth } : undefined}
      {...({ closedby: 'any' } as Record<string, string>)}
    >
      <div className="flex items-center justify-between px-5 py-4 border-b border-[var(--border-subtle)]">
        <h1 id={titleId} className="text-base font-semibold m-0">
          {title}
        </h1>
        <button
          type="button"
          onClick={() => dialogRef.current?.close()}
          aria-label="关闭弹窗"
          className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-surface-2)] cursor-pointer"
        >
          <X className="w-4 h-4" />
        </button>
      </div>
      <div className="p-5 max-h-[75vh] overflow-y-auto">{children}</div>
    </dialog>
  );
};
