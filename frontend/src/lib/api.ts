import type {
  ComponentSearchRequest,
  ComponentSearchResponse,
  ChatHistoryMessage,
  ChatRetrievalEvent,
  ChatSseHandler,
  HealthResponse,
  HvacRecommendationRequest,
  HvacRecommendationResponse,
  PairedMatchupsRequest,
  PairedMatchupsResponse,
  ShopifyProductDetail,
  ShopifyProductExampleQuestionsResponse,
  ShopifyProductFaqResponse,
  ShopifyProductSearchResponse,
  ShopifySyncStartRequest,
  ShopifySyncStartResponse,
  ShopifySyncStatusResponse,
  ShopifyProductEnrichStartRequest,
  FaqEnrichStartRequest,
  FaqEnrichStartResponse,
  FaqEnrichStatusResponse,
  ShopifyUiRecommendationsResponse,
  ChatFeedbackResponse,
  ChatRating,
} from "@/types/api"

const API_BASE = "/api/v1"

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  })

  if (!response.ok) {
    let message = `Request failed with status ${response.status}`
    const text = await response.text()
    if (text) {
      try {
        const body = JSON.parse(text) as { detail?: unknown }
        if (body?.detail) {
          message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)
        } else {
          message = text
        }
      } catch {
        message = text
      }
    }
    throw new Error(message)
  }

  return response.json() as Promise<T>
}

export function fetchHealth() {
  return request<HealthResponse>("/health")
}

export function fetchRecommendations(payload: HvacRecommendationRequest) {
  return request<HvacRecommendationResponse>("/recommendations/hvac", {
    method: "POST",
    body: JSON.stringify(payload),
  })
}

export function fetchComponentSearch(payload: ComponentSearchRequest) {
  return request<ComponentSearchResponse>("/hvac/components/search", {
    method: "POST",
    body: JSON.stringify(payload),
  })
}

export function fetchPairedMatchups(payload: PairedMatchupsRequest) {
  return request<PairedMatchupsResponse>("/hvac/components/matchups", {
    method: "POST",
    body: JSON.stringify(payload),
  })
}

export function searchShopifyProducts(query: string, limit = 10) {
  const params = new URLSearchParams({ q: query, limit: String(limit) })
  return request<ShopifyProductSearchResponse>(`/shopify/products/search?${params}`)
}

export function fetchShopifyProduct(productId: string) {
  return request<ShopifyProductDetail>(`/shopify/products/${encodeURIComponent(productId)}`)
}

export function fetchShopifyProductFaq(productId: string) {
  return request<ShopifyProductFaqResponse>(
    `/shopify/products/${encodeURIComponent(productId)}/faq`
  )
}

export function fetchShopifyProductExampleQuestions(productId: string) {
  return request<ShopifyProductExampleQuestionsResponse>(
    `/shopify/products/${encodeURIComponent(productId)}/example-questions`
  )
}

export function fetchShopifyRecommendations(
  productId: string,
  options: {
    similarPerBrand?: number
  } = {}
) {
  const params = new URLSearchParams({
    similar_products_per_brand: String(options.similarPerBrand ?? 8),
  })
  return request<ShopifyUiRecommendationsResponse>(
    `/shopify/products/${encodeURIComponent(productId)}/recommendations?${params}`
  )
}

export function fetchShopifyMatchups(
  productId: string,
  options: { limit?: number; offset?: number; prefer_higher_seer?: boolean } = {}
) {
  const params = new URLSearchParams({
    limit: String(options.limit ?? 25),
    offset: String(options.offset ?? 0),
    prefer_higher_seer: String(options.prefer_higher_seer ?? true),
  })
  return request<ComponentSearchResponse>(
    `/shopify/products/${encodeURIComponent(productId)}/matchups?${params}`
  )
}

export function fetchShopifySyncStatus() {
  return request<ShopifySyncStatusResponse>("/shopify/sync/status")
}

export async function startShopifySync(
  payload: ShopifySyncStartRequest = {}
): Promise<ShopifySyncStartResponse> {
  const response = await fetch(`${API_BASE}/shopify/sync/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      resources: payload.resources,
      rebuild_graph: payload.rebuild_graph ?? true,
      fetch_from_api: payload.fetch_from_api ?? true,
    }),
  })

  const text = await response.text()
  let body: ShopifySyncStartResponse & {
    detail?: string
    message?: string
    job?: ShopifySyncStartResponse["job"]
  }
  try {
    body = text ? (JSON.parse(text) as typeof body) : ({} as typeof body)
  } catch {
    throw new Error(text || `Request failed with status ${response.status}`)
  }

  if (response.status === 409) {
    throw new Error(body.message ?? body.detail ?? "A Shopify sync is already running")
  }

  if (!response.ok) {
    throw new Error(
      typeof body.detail === "string" ? body.detail : `Request failed with status ${response.status}`
    )
  }

  return body
}

export async function startShopifyProductEnrich(
  payload: ShopifyProductEnrichStartRequest = {}
): Promise<ShopifySyncStartResponse> {
  const response = await fetch(`${API_BASE}/shopify/products/enrich/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      skip_already_enriched: payload.skip_already_enriched ?? true,
      rebuild_graph: payload.rebuild_graph ?? true,
    }),
  })

  const text = await response.text()
  let body: ShopifySyncStartResponse & {
    detail?: string
    message?: string
    job?: ShopifySyncStartResponse["job"]
  }
  try {
    body = text ? (JSON.parse(text) as typeof body) : ({} as typeof body)
  } catch {
    throw new Error(text || `Request failed with status ${response.status}`)
  }

  if (response.status === 409) {
    throw new Error(body.message ?? body.detail ?? "A Shopify sync is already running")
  }

  if (!response.ok) {
    throw new Error(
      typeof body.detail === "string" ? body.detail : `Request failed with status ${response.status}`
    )
  }

  return body
}

export function fetchFaqEnrichStatus() {
  return request<FaqEnrichStatusResponse>("/shopify/faq/status")
}

export async function startFaqEnrich(
  payload: FaqEnrichStartRequest = {}
): Promise<FaqEnrichStartResponse> {
  const response = await fetch(`${API_BASE}/shopify/faq/enrich/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      force: payload.force ?? false,
      limit: payload.limit ?? null,
      product_id: payload.product_id ?? null,
    }),
  })

  const text = await response.text()
  let body: FaqEnrichStartResponse & {
    detail?: string
    message?: string
    job?: FaqEnrichStartResponse["job"]
  }
  try {
    body = text ? (JSON.parse(text) as typeof body) : ({} as typeof body)
  } catch {
    throw new Error(text || `Request failed with status ${response.status}`)
  }

  if (response.status === 409) {
    throw new Error(body.message ?? body.detail ?? "FAQ enrichment is already running")
  }

  if (!response.ok) {
    throw new Error(
      typeof body.detail === "string" ? body.detail : `Request failed with status ${response.status}`
    )
  }

  return body
}

function parseSseChunk(
  buffer: string,
  onEvent: (event: string, data: string) => void
): string {
  const parts = buffer.split("\n\n")
  const rest = parts.pop() ?? ""
  for (const part of parts) {
    if (!part.trim()) continue
    let eventName = "message"
    const dataLines: string[] = []
    for (const line of part.split("\n")) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trim())
      }
    }
    if (dataLines.length) {
      onEvent(eventName, dataLines.join("\n"))
    }
  }
  return rest
}

export async function streamChatMessage(
  payload: {
    message: string
    productId?: string
    history?: ChatHistoryMessage[]
  },
  handlers: ChatSseHandler,
  signal?: AbortSignal
): Promise<void> {
  const body: Record<string, unknown> = {
    message: payload.message,
    history: payload.history ?? [],
  }
  const productId = payload.productId?.trim()
  if (productId) {
    body.product_id = productId
  }

  const response = await fetch(`${API_BASE}/chat/messages`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  })

  if (!response.ok) {
    const text = await response.text()
    let message = `Request failed with status ${response.status}`
    if (text) {
      try {
        const body = JSON.parse(text) as { detail?: unknown }
        if (body?.detail) {
          message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail)
        } else {
          message = text
        }
      } catch {
        message = text
      }
    }
    throw new Error(message)
  }

  if (!response.body) {
    throw new Error("Chat response had no body")
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ""

  const handleEvent = (event: string, data: string) => {
    let parsed: Record<string, unknown> = {}
    try {
      parsed = JSON.parse(data) as Record<string, unknown>
    } catch {
      return
    }

    if (event === "token" && typeof parsed.text === "string") {
      handlers.onToken?.(parsed.text)
    } else if (event === "retrieval") {
      handlers.onRetrieval?.(parsed as unknown as ChatRetrievalEvent)
    } else if (event === "error" && typeof parsed.message === "string") {
      handlers.onError?.(parsed.message)
    } else if (event === "done") {
      handlers.onDone?.({
        ok: Boolean(parsed.ok),
        refused: typeof parsed.refused === "string" ? parsed.refused : undefined,
        messageId:
          typeof parsed.message_id === "string" ? parsed.message_id : undefined,
      })
    }
  }

  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    buffer = parseSseChunk(buffer, handleEvent)
  }
  if (buffer.trim()) {
    parseSseChunk(buffer + "\n\n", handleEvent)
  }
}

export function submitChatFeedback(
  messageId: string,
  payload: { rating: ChatRating; productId?: string }
) {
  const body: Record<string, unknown> = { rating: payload.rating }
  const productId = payload.productId?.trim()
  if (productId) {
    body.product_id = productId
  }
  return request<ChatFeedbackResponse>(
    `/chat/messages/${encodeURIComponent(messageId)}/feedback`,
    {
      method: "POST",
      body: JSON.stringify(body),
    }
  )
}

export function clearChatFeedback(messageId: string) {
  return request<ChatFeedbackResponse>(
    `/chat/messages/${encodeURIComponent(messageId)}/feedback`,
    { method: "DELETE" }
  )
}
