/**
 * Formatadores compartilhados pelos cards. Criar um Intl.DateTimeFormat custa caro;
 * `toLocaleTimeString` cria um a cada chamada, e a lista de resultados chama centenas de vezes.
 */
const TIME_FORMAT = new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" });

/** Hora no padrão HH:MM; devolve o texto original se a data for inválida. */
export function formatTime(isoString: string): string {
  const d = new Date(isoString);
  return Number.isNaN(d.getTime()) ? isoString : TIME_FORMAT.format(d);
}

const DATE_TIME_FORMAT = new Intl.DateTimeFormat("pt-BR", {
  day: "2-digit",
  month: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

/** Data e hora curtas ("07/11, 15:12"); devolve o texto original se a data for inválida. */
export function formatDateTime(isoString: string): string {
  const d = new Date(isoString);
  return Number.isNaN(d.getTime()) ? isoString : DATE_TIME_FORMAT.format(d);
}

/**
 * Idade de um instante em relação a `nowMs`: "agora", "há 12 min", "há 2 h".
 * Acima de um dia (ou sem relógio, `nowMs` = 0) devolve a data e hora.
 */
export function formatAge(isoString: string, nowMs: number): string | null {
  const t = new Date(isoString).getTime();
  if (Number.isNaN(t)) return null;
  if (!nowMs) return formatDateTime(isoString);
  const minutes = Math.floor(Math.max(0, nowMs - t) / 60_000);
  if (minutes < 1) return "agora";
  if (minutes < 60) return `há ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `há ${hours} h`;
  return formatDateTime(isoString);
}

/** Minutos em "Xh Ym". */
export function formatDuration(minutes: number): string {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h === 0) return `${m}m`;
  if (m === 0) return `${h}h`;
  return `${h}h ${m}m`;
}
