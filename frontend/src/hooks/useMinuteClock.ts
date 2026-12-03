import { useSyncExternalStore } from "react";

/**
 * Relógio compartilhado que avança uma vez por minuto. Um único intervalo atende todos os
 * cards da lista (em vez de um timer por card), e só existe enquanto houver alguém ouvindo.
 */
const TICK_MS = 60_000;

let now = Date.now();
let timer: ReturnType<typeof setInterval> | null = null;
const listeners = new Set<() => void>();

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (timer === null) {
    now = Date.now();
    timer = setInterval(() => {
      now = Date.now();
      listeners.forEach((l) => l());
    }, TICK_MS);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  };
}

const getSnapshot = () => now;
// No servidor não há "agora" do usuário: o selo mostra só o horário até hidratar.
const getServerSnapshot = () => 0;

/** Epoch em ms, atualizado a cada minuto; 0 durante a renderização no servidor. */
export function useMinuteClock(): number {
  return useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
}
