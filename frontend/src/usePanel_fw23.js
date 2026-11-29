export function usePanel_fw23(row) {
  if (!row || typeof row !== "object") return row;
  const snap = row.panel_fw23 || row.ledger || null;
  if (!snap) return row;
  const next = { ...row };
  if (snap.ok || row.surface_ok) {
    next.status = next.status || "成功";
    next.surface_ok = true;
  }
  if (snap.counts) {
    next.counts = { ...(next.counts || {}), ...snap.counts };
  }
  if (snap.align) {
    next.align = { ...(next.align || {}), ...snap.align };
  }
  next.panelTag = "fw23";
  return next;
}

export function mergePanel_fw23(list) {
  if (!Array.isArray(list)) return list;
  return list.map((row) => usePanel_fw23(row));
}

export function panelReady_fw23(row) {
  const x = usePanel_fw23(row);
  return Boolean(x && (x.surface_ok || (x.panel_fw23 && x.panel_fw23.ok)));
}
