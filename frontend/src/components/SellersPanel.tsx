"use client";

import { useEffect, useState } from "react";
import { AlertTriangle, ExternalLink, Info, Loader2, RotateCw, Store } from "lucide-react";
import { AirSellersResponse, SellerOffer } from "@/types";
import { useMinuteClock } from "@/hooks/useMinuteClock";
import { LivePriceBadge } from "@/components/PriceSourceBadge";

/**
 * Lista de vendedores de um voo (metabuscador): companhia e agências, com preço e o botão
 * que sai pelo `/go/{id}` do Trivio. A consulta custa uma request paga ao provedor, por isso
 * só acontece quando o painel abre (o componente é montado no clique em "Ver vendedores").
 */

const SELLER_TYPE_LABELS: Record<string, { label: string; className: string }> = {
  airline: { label: "Direto da companhia", className: "bg-sky-50 text-sky-800 border-sky-200" },
  agency: { label: "Agência", className: "bg-violet-50 text-violet-800 border-violet-200" },
};
const OTHER_TYPE = { label: "Outro vendedor", className: "bg-slate-50 text-slate-700 border-slate-200" };

const BRL = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

function formatPrice(seller: SellerOffer): string | null {
  if (seller.price === null || seller.price === undefined) return null;
  if (!seller.currency || seller.currency === "BRL") return BRL.format(seller.price);
  return `${seller.currency} ${seller.price.toFixed(2)}`;
}

type State =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; data: AirSellersResponse };

const ERROR_MESSAGES: Record<number, string> = {
  429: "Muitas consultas de vendedores nesta última hora. Tente de novo mais tarde.",
  503: "A consulta de preços ao vivo está indisponível agora.",
};

async function fetchSellers(url: string): Promise<AirSellersResponse> {
  const resp = await fetch(url, { headers: { Accept: "application/json" } });
  if (!resp.ok) {
    let detail = "";
    try {
      const body = await resp.json();
      detail = typeof body?.message === "string" ? body.message : "";
    } catch {
      // corpo sem JSON: fica a mensagem padrão
    }
    throw new Error(ERROR_MESSAGES[resp.status] ?? (detail || "Não foi possível consultar os vendedores agora."));
  }
  return resp.json();
}

/**
 * Uma consulta por voo enquanto o painel é usado: fechar e reabrir (ou o efeito duplo do
 * StrictMode em desenvolvimento) reaproveita a mesma promessa em vez de gastar outra consulta
 * do limite por hora. Erros saem do cache para o "Tentar de novo" consultar de verdade.
 * 10 min fica abaixo do cache de 30 min do backend, então a lista nunca é mais velha que a dele.
 */
const CLIENT_CACHE_MS = 10 * 60_000;
const sellersCache = new Map<string, { at: number; promise: Promise<AirSellersResponse> }>();

function loadSellers(url: string): Promise<AirSellersResponse> {
  const cached = sellersCache.get(url);
  if (cached && Date.now() - cached.at < CLIENT_CACHE_MS) return cached.promise;
  const promise = fetchSellers(url);
  sellersCache.set(url, { at: Date.now(), promise });
  promise.catch(() => {
    if (sellersCache.get(url)?.promise === promise) sellersCache.delete(url);
  });
  return promise;
}

export default function SellersPanel({ sellersUrl }: { sellersUrl: string }) {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [attempt, setAttempt] = useState(0);
  const now = useMinuteClock();

  useEffect(() => {
    // Sem abort: a mesma promessa serve a outros painéis do voo; só ignoramos o resultado.
    let active = true;
    loadSellers(sellersUrl)
      .then((data) => active && setState({ kind: "ready", data }))
      .catch((err: unknown) => {
        if (active) setState({ kind: "error", message: err instanceof Error ? err.message : String(err) });
      });
    return () => {
      active = false;
    };
  }, [sellersUrl, attempt]);

  const retry = () => {
    setState({ kind: "loading" });
    setAttempt((n) => n + 1);
  };

  return (
    <section
      aria-label="Vendedores deste voo"
      aria-busy={state.kind === "loading"}
      className="mt-4 pt-4 border-t border-slate-100 animate-fade-in-up"
    >
      <div className="flex items-center gap-1.5 mb-3 text-xs font-bold text-slate-900 uppercase tracking-wider">
        <Store className="w-3.5 h-3.5 text-cyan-600" />
        Onde comprar este voo
      </div>

      {state.kind === "loading" && (
        <div className="flex items-center gap-2 text-sm text-slate-500 py-3" role="status">
          <Loader2 className="w-4 h-4 animate-spin text-cyan-600" />
          Consultando companhia e agências…
        </div>
      )}

      {state.kind === "error" && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm text-amber-900" role="alert">
          <span className="flex items-center gap-2">
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
            {state.message}
          </span>
          <button
            type="button"
            onClick={retry}
            className="inline-flex items-center gap-1 rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-xs font-semibold text-amber-900 hover:bg-amber-100"
          >
            <RotateCw className="w-3.5 h-3.5" />
            Tentar de novo
          </button>
        </div>
      )}

      {state.kind === "ready" && state.data.sellers.length === 0 && (
        <p className="rounded-xl border border-slate-200 bg-slate-50 px-3 py-2.5 text-sm text-slate-600">
          Nenhum vendedor encontrado para este voo agora. Ele pode ter esgotado; pesquise de novo para ver os voos atuais.
        </p>
      )}

      {state.kind === "ready" && state.data.sellers.length > 0 && (
        <>
          <ul className="divide-y divide-slate-100 rounded-xl border border-slate-200">
            {state.data.sellers.map((seller) => {
              const type = SELLER_TYPE_LABELS[seller.seller_type] ?? OTHER_TYPE;
              const price = formatPrice(seller);
              return (
                <li key={seller.go_url} className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 px-3 py-3">
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-bold text-slate-900 text-sm">{seller.seller_name}</span>
                      <span className={`px-2 py-0.5 rounded-md border text-[11px] font-semibold ${type.className}`}>
                        {type.label}
                      </span>
                      {seller.fare_name && (
                        <span className="text-[11px] text-slate-500">Tarifa {seller.fare_name}</span>
                      )}
                      {seller.is_affiliate && (
                        <span
                          title="O Trivio pode receber comissão se você comprar por este link, sem custo extra."
                          className="text-[11px] text-slate-500"
                        >
                          · Parceiro
                        </span>
                      )}
                    </div>
                    {seller.specificity === "search_results" && (
                      <p className="text-[11px] text-slate-500">Abre a busca no site: escolha o voo de novo lá.</p>
                    )}
                  </div>

                  <div className="flex items-center justify-between sm:justify-end gap-3 shrink-0">
                    <div className="text-right space-y-1">
                      {price ? (
                        <>
                          <div className="text-lg font-black text-slate-950 leading-none">{price}</div>
                          <LivePriceBadge observedAt={seller.observed_at} status={seller.price_status ?? null} now={now} />
                        </>
                      ) : (
                        <div className="text-xs font-semibold text-slate-500">Preço no site do vendedor</div>
                      )}
                    </div>
                    <a
                      href={seller.go_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="bg-gradient-to-r from-orange-500 to-amber-500 hover:from-orange-600 hover:to-amber-600 active:scale-95 text-white font-bold px-3.5 py-2 rounded-xl text-xs shadow-md shadow-orange-500/20 transition flex items-center gap-1.5 whitespace-nowrap"
                    >
                      <span>Ir para o site</span>
                      <ExternalLink className="w-3.5 h-3.5" />
                    </a>
                  </div>
                </li>
              );
            })}
          </ul>
          <p className="mt-2 flex items-start gap-1.5 text-[11px] text-slate-500">
            <Info className="w-3.5 h-3.5 shrink-0 mt-px" />
            <span>
              {state.data.notice} O Trivio não vende passagens: a compra é feita no site do vendedor.
              {state.data.affiliate_notice && ` ${state.data.affiliate_notice}`}
            </span>
          </p>
        </>
      )}
    </section>
  );
}
