import { useEffect, useRef, useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { Loader2, MessageCircle, SendHorizontal, ThumbsDown, ThumbsUp, X } from "lucide-react"

import { Button } from "@/components/ui/button"
import {
  clearChatFeedback,
  fetchShopifyProductExampleQuestions,
  streamChatMessage,
  submitChatFeedback,
} from "@/lib/api"
import { cn } from "@/lib/utils"
import type { ChatHistoryMessage, ChatRating } from "@/types/api"

interface ProductFloatingChatProps {
  productId?: string
  productTitle?: string
}

interface ChatMessage {
  id: string
  role: "user" | "assistant"
  content: string
  error?: string | null
  messageId?: string
  rating?: ChatRating | null
  feedbackPending?: boolean
  feedbackError?: string | null
}

export function ProductFloatingChat({
  productId,
  productTitle,
}: ProductFloatingChatProps) {
  const [open, setOpen] = useState(false)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState("")
  const [isStreaming, setIsStreaming] = useState(false)
  const bottomRef = useRef<HTMLDivElement | null>(null)
  const abortRef = useRef<AbortController | null>(null)

  const scopedProductId = productId?.trim() || undefined
  const headerTitle = scopedProductId
    ? productTitle?.trim() || scopedProductId
    : "ProductGPT"
  const scopeHint = scopedProductId
    ? "Scoped to this product only · no pricing"
    : "General HVAC & catalog help · no pricing"
  const emptyHint = scopedProductId
    ? "Ask about matchups, SKU, compatible parts, or customers-also-bought for this product."
    : "Ask about HVAC systems, model matchups, or search the Shopify catalog."
  const placeholder = scopedProductId
    ? "Ask about this product…"
    : "Ask about HVAC or products…"

  const exampleQuestionsQuery = useQuery({
    queryKey: ["shopify-example-questions", scopedProductId],
    queryFn: () => fetchShopifyProductExampleQuestions(scopedProductId!),
    staleTime: 60_000,
    enabled: Boolean(scopedProductId),
  })

  const exampleQuestions = (exampleQuestionsQuery.data?.example_questions ?? [])
    .filter(Boolean)
    .slice(0, 4)

  // Reset thread when the selected product changes.
  useEffect(() => {
    abortRef.current?.abort()
    setMessages([])
    setInput("")
    setIsStreaming(false)
    setOpen(false)
  }, [scopedProductId])

  useEffect(() => {
    if (open) {
      bottomRef.current?.scrollIntoView({ behavior: "smooth" })
    }
  }, [messages, isStreaming, open])

  useEffect(() => {
    return () => {
      abortRef.current?.abort()
    }
  }, [])

  async function handleSend(rawText?: string) {
    const text = (rawText ?? input).trim()
    if (!text || isStreaming) return

    const history: ChatHistoryMessage[] = messages
      .filter((m) => m.content)
      .slice(-12)
      .map((m) => ({ role: m.role, content: m.content }))

    const userMessage: ChatMessage = {
      id: `u-${Date.now()}`,
      role: "user",
      content: text,
    }
    const assistantId = `a-${Date.now()}`
    const assistantMessage: ChatMessage = {
      id: assistantId,
      role: "assistant",
      content: "",
    }

    setMessages((prev) => [...prev, userMessage, assistantMessage])
    setInput("")
    setIsStreaming(true)

    const controller = new AbortController()
    abortRef.current = controller

    try {
      await streamChatMessage(
        { message: text, history, productId: scopedProductId },
        {
          onToken: (chunk) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, content: m.content + chunk } : m
              )
            )
          },
          onError: (message) => {
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId
                  ? {
                      ...m,
                      error: message,
                      content: m.content || "Something went wrong while answering.",
                    }
                  : m
              )
            )
          },
          onDone: (meta) => {
            if (!meta.messageId) return
            setMessages((prev) =>
              prev.map((m) =>
                m.id === assistantId ? { ...m, messageId: meta.messageId } : m
              )
            )
          },
        },
        controller.signal
      )
    } catch (error) {
      if ((error as Error).name === "AbortError") return
      const message = error instanceof Error ? error.message : "Chat request failed"
      setMessages((prev) =>
        prev.map((m) =>
          m.id === assistantId
            ? { ...m, error: message, content: m.content || message }
            : m
        )
      )
    } finally {
      setIsStreaming(false)
      abortRef.current = null
    }
  }

  async function handleFeedback(assistantDomId: string, rating: ChatRating) {
    const current = messages.find((item) => item.id === assistantDomId)
    if (!current?.messageId || current.feedbackPending) return

    const messageId = current.messageId
    const nextRating = current.rating === rating ? null : rating
    const previousRating = current.rating ?? null

    setMessages((prev) =>
      prev.map((item) =>
        item.id === assistantDomId
          ? { ...item, rating: nextRating, feedbackPending: true, feedbackError: null }
          : item
      )
    )

    try {
      if (nextRating === null) {
        await clearChatFeedback(messageId)
      } else {
        await submitChatFeedback(messageId, {
          rating: nextRating,
          productId: scopedProductId,
        })
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : "Could not save feedback"
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantDomId
            ? { ...item, rating: previousRating, feedbackError: message }
            : item
        )
      )
    } finally {
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantDomId ? { ...item, feedbackPending: false } : item
        )
      )
    }
  }

  function handleExampleClick(question: string) {
    if (isStreaming) return
    setOpen(true)
    void handleSend(question)
  }

  return (
    <div className="pointer-events-none fixed bottom-4 right-4 z-50 flex flex-col items-end gap-3 sm:bottom-6 sm:right-6">
      {open && (
        <div
          className={cn(
            "pointer-events-auto flex w-[min(100vw-2rem,24rem)] flex-col overflow-hidden rounded-2xl border bg-background shadow-xl",
            "h-[min(70svh,32rem)]"
          )}
        >
          <div className="flex items-start justify-between gap-2 border-b bg-muted/40 px-3 py-2.5">
            <div className="min-w-0">
              <p className="text-sm font-semibold">
                {scopedProductId ? "Ask about this product" : "Ask ProductGPT"}
              </p>
              <p className="truncate text-xs text-muted-foreground" title={headerTitle}>
                {headerTitle}
              </p>
              <p className="mt-0.5 text-[10px] text-muted-foreground">{scopeHint}</p>
            </div>
            <Button
              type="button"
              variant="ghost"
              size="icon-sm"
              className="shrink-0"
              onClick={() => setOpen(false)}
              aria-label="Close chat"
            >
              <X className="size-4" />
            </Button>
          </div>

          <div className="flex-1 space-y-3 overflow-y-auto p-3">
            {messages.length === 0 && (
              <div className="space-y-3">
                <div className="rounded-lg border border-dashed bg-muted/30 p-3 text-xs text-muted-foreground">
                  {emptyHint}
                </div>
                {exampleQuestions.length > 0 && (
                  <div className="flex flex-col items-stretch gap-2">
                    <p className="text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                      Try asking
                    </p>
                    {exampleQuestions.map((question) => (
                      <button
                        key={question}
                        type="button"
                        disabled={isStreaming}
                        onClick={() => handleExampleClick(question)}
                        className="rounded-2xl border bg-card px-3 py-2 text-left text-xs leading-snug text-foreground shadow-sm transition-colors hover:bg-muted/60 disabled:opacity-60"
                      >
                        {question}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {messages.map((message) => (
              <div
                key={message.id}
                className={
                  message.role === "user"
                    ? "ml-auto max-w-[90%] rounded-2xl bg-primary px-3 py-2 text-xs text-primary-foreground"
                    : "mr-auto max-w-[95%] space-y-1.5"
                }
              >
                {message.role === "assistant" && (
                  <p className="text-[10px] font-medium text-muted-foreground">Assistant</p>
                )}
                <div
                  className={
                    message.role === "assistant"
                      ? "rounded-2xl border bg-card px-3 py-2 text-xs leading-relaxed whitespace-pre-wrap"
                      : "whitespace-pre-wrap"
                  }
                >
                  {message.content ||
                    (isStreaming && message.role === "assistant" ? "…" : "")}
                </div>
                {message.error && (
                  <p className="text-[11px] text-destructive">{message.error}</p>
                )}
                {message.role === "assistant" && message.messageId && !message.error && (
                  <div className="flex items-center gap-0.5 pl-0.5">
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      className={cn(
                        "text-muted-foreground",
                        message.rating === "like" && "text-primary"
                      )}
                      aria-label="Like this response"
                      aria-pressed={message.rating === "like"}
                      disabled={Boolean(message.feedbackPending)}
                      onClick={() => void handleFeedback(message.id, "like")}
                    >
                      <ThumbsUp
                        className={cn(
                          "size-3.5",
                          message.rating === "like" && "fill-current"
                        )}
                      />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      className={cn(
                        "text-muted-foreground",
                        message.rating === "dislike" && "text-destructive"
                      )}
                      aria-label="Dislike this response"
                      aria-pressed={message.rating === "dislike"}
                      disabled={Boolean(message.feedbackPending)}
                      onClick={() => void handleFeedback(message.id, "dislike")}
                    >
                      <ThumbsDown
                        className={cn(
                          "size-3.5",
                          message.rating === "dislike" && "fill-current"
                        )}
                      />
                    </Button>
                    {message.feedbackError && (
                      <p className="ml-1 text-[10px] text-destructive">
                        {message.feedbackError}
                      </p>
                    )}
                  </div>
                )}
              </div>
            ))}
            <div ref={bottomRef} />
          </div>

          <form
            className="flex items-end gap-2 border-t p-2.5"
            onSubmit={(event) => {
              event.preventDefault()
              void handleSend()
            }}
          >
            <textarea
              value={input}
              onChange={(event) => setInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault()
                  void handleSend()
                }
              }}
              rows={2}
              placeholder={placeholder}
              disabled={isStreaming}
              className="min-h-14 flex-1 resize-none rounded-lg border bg-background px-2.5 py-2 text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring/50 disabled:opacity-60"
            />
            <Button
              type="submit"
              size="sm"
              disabled={isStreaming || !input.trim()}
              className="shrink-0"
            >
              {isStreaming ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <SendHorizontal className="size-3.5" />
              )}
            </Button>
          </form>
        </div>
      )}

      {!open && exampleQuestions.length > 0 && (
        <div
          className="pointer-events-auto flex w-[min(100vw-5rem,18rem)] flex-col items-end gap-2"
          aria-label="Suggested questions"
        >
          {exampleQuestions.map((question) => (
            <button
              key={question}
              type="button"
              disabled={isStreaming}
              onClick={() => handleExampleClick(question)}
              className={cn(
                "max-w-full rounded-2xl rounded-br-md border bg-background px-3 py-2 text-left text-xs leading-snug shadow-md",
                "transition-colors hover:bg-muted/70 disabled:opacity-60"
              )}
            >
              {question}
            </button>
          ))}
        </div>
      )}

      <Button
        type="button"
        size="lg"
        className="pointer-events-auto gap-2 rounded-full shadow-lg"
        onClick={() => setOpen((prev) => !prev)}
        aria-expanded={open}
        aria-label={open ? "Close product chat" : "Open product chat"}
      >
        {open ? <X className="size-4" /> : <MessageCircle className="size-4" />}
        {open ? "Close" : "Ask AI"}
      </Button>
    </div>
  )
}
