export type Span = { start: string; end: string };

export type ResourceView = {
  resource: { id: number; name: string; timezone: string; capacity: number; slot_step_min: number };
  slots: (Span & { units_free: number })[];
  open: Span[];
  blackouts: (Span & { reason: string })[];
  bookings: (Span & { unit: number; status: "held" | "confirmed"; blocked: Span })[];
};

export type Availability = { window: Span; results: ResourceView[] };

export type Booking = Span & {
  id: string;
  resource_id: number;
  status: "held" | "confirmed" | "cancelled" | "expired";
  expires_at: string | null;
};

export type WaitlistEntry = Span & {
  id: string;
  resource_id: number;
  status: "waiting" | "offered" | "fulfilled" | "cancelled" | "expired";
  booking_id: string | null;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, { cache: "no-store", ...init });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new ApiError(response.status, body?.message ?? `Request failed (${response.status})`);
  }
  return response.json() as Promise<T>;
}

// One key per intent, kept until the server gives a definite answer, so that
// clicking again after a dropped connection cannot create a second booking.
const pendingKeys = new Map<string, string>();

// crypto.randomUUID only exists on HTTPS and localhost; getRandomValues works everywhere.
const randomKey = () =>
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");

export async function create<T>(path: string, body: object): Promise<T> {
  const payload = JSON.stringify(body);
  const intent = path + payload;
  const key = pendingKeys.get(intent) ?? randomKey();
  pendingKeys.set(intent, key);
  try {
    const result = await api<T>(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      body: payload,
    });
    pendingKeys.delete(intent);
    return result;
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) pendingKeys.delete(intent);
    throw error;
  }
}
