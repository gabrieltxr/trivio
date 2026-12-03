"use client";

import { AlertTriangle, Calculator, Radio } from "lucide-react";
import { FareQuote } from "@/types";
import { useMinuteClock } from "@/hooks/useMinuteClock";
import { formatAge, formatDateTime } from "@/lib/format";

/**
 * Selo que diz de onde vem o preço do card: consulta ao vivo no provedor (com a idade da
 * consulta) ou estimativa do Trivio (ANTT, GTFS ou conexão com trecho estimado).
 */

const BASE = "inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold border";

const ESTIMATE_LABELS: Record<string, string> = {
  antt_projection: "Estimativa ANTT",
  gtfs_fare_regulated: "Tarifa regulada GTFS",
  "antt_projection+ignav": "Ônibus estimado + voo ao vivo",
};

export default function PriceSourceBadge({ quote }: { quote: FareQuote }) {
  const meta = quote.route_metadata || {};
  const now = useMinuteClock();

  if (meta.is_simulated === true) {
    const basis = typeof meta.price_basis === "string" ? meta.price_basis : "";
    return (
      <span
        title={meta.simulation_notice || "Estimativa do Trivio, sem tarifa real de mercado."}
        className={`${BASE} bg-slate-100 text-slate-700 border-slate-300`}
      >
        <Calculator className="w-3.5 h-3.5 text-slate-500" />
        {ESTIMATE_LABELS[basis] ?? "Estimativa"}
      </span>
    );
  }

  const observedAt = typeof meta.price_observed_at === "string" ? meta.price_observed_at : null;

  if (meta.price_suspect === true) {
    const observedText = observedAt ? `Consultado em ${formatDateTime(observedAt)}.` : "";
    return (
      <span
        title={`O provedor devolveu o mesmo preço para ${meta.price_suspect_flights ?? "vários"} voos diferentes. Confira na oferta antes de decidir. ${observedText}`.trim()}
        className={`${BASE} bg-amber-50 text-amber-900 border-amber-300`}
      >
        <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
        Ao vivo · preço a conferir
      </span>
    );
  }

  return (
    <LivePriceBadge
      observedAt={observedAt}
      status={typeof meta.price_status === "string" ? meta.price_status : null}
      now={now}
    />
  );
}

/**
 * Selo de preço ao vivo, com a idade da consulta. Usado no card e na lista de vendedores.
 * `status` "unverified" vira "não confirmado"; sem `status` (preço não informado), "sem preço".
 * Recebe `now` de quem já assina o relógio, para não criar uma assinatura por linha.
 */
export function LivePriceBadge({
  observedAt,
  status,
  now,
}: {
  observedAt: string | null;
  status: string | null;
  now: number;
}) {
  const age = observedAt ? formatAge(observedAt, now) : null;
  const ageSuffix = age ? ` · ${age}` : "";
  const observedText = observedAt ? `Consultado em ${formatDateTime(observedAt)}.` : "";

  if (status === "unverified") {
    return (
      <span
        title={`Preço ao vivo ainda não confirmado pelo vendedor. Pode mudar na oferta. ${observedText}`.trim()}
        className={`${BASE} bg-amber-50 text-amber-900 border-amber-300`}
      >
        <Radio className="w-3.5 h-3.5 text-amber-600" />
        Ao vivo · não confirmado{ageSuffix}
      </span>
    );
  }

  return (
    <span
      title={`Preço consultado ao vivo no provedor. ${observedText}`.trim()}
      className={`${BASE} bg-emerald-50 text-emerald-800 border-emerald-300`}
    >
      <span className="relative flex w-2 h-2" aria-hidden="true">
        <span className="absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-60 motion-safe:animate-ping" />
        <span className="relative inline-flex w-2 h-2 rounded-full bg-emerald-500" />
      </span>
      Preço ao vivo{ageSuffix}
    </span>
  );
}
