export interface Priced {
  name: string;
}
export interface Collection extends Priced {
  base: number;
}
export interface Option extends Priced {
  add: number;
}
export interface Catalog {
  currency: string;
  collections: Record<string, Collection>;
  finishes: Record<string, Option>;
  straps: Record<string, Option>;
}
export interface Selection {
  collection: string;
  finish: string;
  strap: string;
}
export interface Quote {
  currency: string;
  lines: { label: string; amount: number }[];
  total: number;
}
export type JoinResult = "joined" | "already";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

const pick = <T>(table: Record<string, T>, key: string, kind: string): T => {
  const hit = Object.hasOwn(table, key) ? table[key] : undefined;
  if (hit === undefined) throw new RangeError(`Unknown ${kind}: ${key}`);
  return hit;
};

/** Mirrors the server's pricing so the UI can preview totals offline. */
export function computeQuote(catalog: Catalog, sel: Selection): Quote {
  const c = pick(catalog.collections, sel.collection, "collection");
  const f = pick(catalog.finishes, sel.finish, "finish");
  const s = pick(catalog.straps, sel.strap, "strap");
  return {
    currency: catalog.currency,
    lines: [
      { label: c.name, amount: c.base },
      { label: f.name, amount: f.add },
      { label: s.name, amount: s.add },
    ],
    total: c.base + f.add + s.add,
  };
}

export const formatMoney = (amount: number, currency: string): string =>
  new Intl.NumberFormat("en-US", { style: "currency", currency, maximumFractionDigits: 0 }).format(amount);

async function request<T>(base: string, path: string, init?: RequestInit): Promise<{ status: number; data: T }> {
  const res = await fetch(new URL(path, base), init);
  const data = (await res.json().catch(() => ({}))) as T & { error?: string };
  if (!res.ok) throw new ApiError(data.error ?? `Request failed (${res.status})`, res.status);
  return { status: res.status, data };
}

const post = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export class AurumClient {
  constructor(private readonly base: string = "http://127.0.0.1:8000") {}

  async catalog(): Promise<Catalog> {
    return (await request<Catalog>(this.base, "/api/catalog")).data;
  }

  async quote(sel: Selection): Promise<Quote> {
    return (await request<Quote>(this.base, "/api/quote", post(sel))).data;
  }

  async joinWaitlist(email: string, config?: Selection): Promise<JoinResult> {
    const { data } = await request<{ status: JoinResult }>(this.base, "/api/waitlist", post({ email, config }));
    return data.status;
  }
}
