import { useState } from "react"
import { useQuery } from "@tanstack/react-query"
import { ChevronDown, HelpCircle, Loader2 } from "lucide-react"

import { Card, CardHeader, CardTitle } from "@/components/ui/card"
import { Skeleton } from "@/components/ui/skeleton"
import { fetchShopifyProductFaq } from "@/lib/api"
import { cn } from "@/lib/utils"

interface ShopifyFaqSectionProps {
  productId: string
}

function FaqSkeleton() {
  return (
    <div className="space-y-2">
      {Array.from({ length: 4 }).map((_, index) => (
        <Skeleton key={index} className="h-12 w-full rounded-lg" />
      ))}
    </div>
  )
}

export function ShopifyFaqSection({ productId }: ShopifyFaqSectionProps) {
  const [openIndex, setOpenIndex] = useState<number | null>(0)

  const faqQuery = useQuery({
    queryKey: ["shopify-faq", productId],
    queryFn: () => fetchShopifyProductFaq(productId),
    enabled: Boolean(productId),
    staleTime: 60_000,
  })

  const items = faqQuery.data?.items ?? []

  return (
    <section className="space-y-3">
      <div className="flex items-center gap-2">
        <HelpCircle className="size-4 text-muted-foreground" />
        <h3 className="text-sm font-semibold uppercase tracking-wide text-muted-foreground">
          Frequently asked questions
        </h3>
        {faqQuery.isFetching && !faqQuery.isLoading && (
          <Loader2 className="size-3.5 animate-spin text-muted-foreground" />
        )}
      </div>

      {faqQuery.isLoading ? (
        <FaqSkeleton />
      ) : items.length === 0 ? (
        <Card className="shadow-none">
          <CardHeader className="py-4">
            <CardTitle className="text-sm font-normal text-muted-foreground">
              No FAQ yet for this product. Run{" "}
              <code className="rounded bg-muted px-1 py-0.5 text-xs">
                enrich_product_faq.py --enrich
              </code>{" "}
              on the server to generate them.
            </CardTitle>
          </CardHeader>
        </Card>
      ) : (
        <div className="divide-y overflow-hidden rounded-xl border bg-card">
          {items.map((item, index) => {
            const open = openIndex === index
            return (
              <div key={`${index}-${item.question}`}>
                <button
                  type="button"
                  className="flex w-full items-start justify-between gap-3 px-4 py-3 text-left transition-colors hover:bg-muted/40"
                  aria-expanded={open}
                  onClick={() => setOpenIndex(open ? null : index)}
                >
                  <span className="text-sm font-medium leading-snug">{item.question}</span>
                  <ChevronDown
                    className={cn(
                      "mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform",
                      open && "rotate-180"
                    )}
                  />
                </button>
                {open && (
                  <div className="px-4 pb-4 text-sm leading-relaxed text-muted-foreground">
                    {item.answer}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      )}
    </section>
  )
}
