import { useEffect, useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import {
  CheckCircle2,
  FileSearch,
  HelpCircle,
  Layers,
  Loader2,
  Package,
  RefreshCw,
  ShoppingCart,
  Users,
  XCircle,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import {
  fetchFaqEnrichStatus,
  fetchShopifySyncStatus,
  startFaqEnrich,
  startShopifyProductEnrich,
  startShopifySync,
} from "@/lib/api"
import type { FaqEnrichJobStatus, ShopifySyncStartRequest } from "@/types/api"

type SyncResource = "products" | "customers" | "orders" | "option_sets"

const RESOURCES: Array<{
  key: SyncResource
  title: string
  description: string
  icon: typeof Package
  countKey: "products" | "customers" | "orders" | "option_sets"
}> = [
  {
    key: "products",
    title: "Products",
    description: "Fetch catalog from Worxstream → SQLite → rebuild ProductGraph.",
    icon: Package,
    countKey: "products",
  },
  {
    key: "customers",
    title: "Customers",
    description: "Fetch customers into SQLite (no graph rebuild).",
    icon: Users,
    countKey: "customers",
  },
  {
    key: "orders",
    title: "Orders",
    description: "Fetch orders into SQLite (no graph rebuild).",
    icon: ShoppingCart,
    countKey: "orders",
  },
  {
    key: "option_sets",
    title: "Option sets",
    description: "Fetch option sets → update compatible accessory links (fast, no full graph rebuild).",
    icon: Layers,
    countKey: "option_sets",
  },
]

function formatTime(value: string | null | undefined) {
  if (!value) return "—"
  try {
    return new Date(value).toLocaleString()
  } catch {
    return value
  }
}

export function SettingsPage() {
  const queryClient = useQueryClient()

  const { data: syncStatus, isLoading, isError, error } = useQuery({
    queryKey: ["shopify-sync-status"],
    queryFn: fetchShopifySyncStatus,
    refetchInterval: (query) =>
      query.state.data?.job.state === "running" ? 2_000 : 15_000,
    staleTime: 2_000,
  })

  const {
    data: faqStatus,
    isLoading: faqLoading,
    isError: faqIsError,
    error: faqError,
  } = useQuery({
    queryKey: ["faq-enrich-status"],
    queryFn: fetchFaqEnrichStatus,
    refetchInterval: (query) =>
      query.state.data?.job.state === "running" ? 5_000 : 15_000,
    staleTime: 2_000,
    retry: 5,
    retryDelay: (attempt) => Math.min(1_000 * 2 ** attempt, 10_000),
  })

  const syncMutation = useMutation({
    mutationFn: (payload: ShopifySyncStartRequest) => startShopifySync(payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["shopify-sync-status"] })
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: ["shopify-sync-status"] })
    },
  })

  const [faqBatchSize, setFaqBatchSize] = useState("")
  const faqLimit = (() => {
    const n = Number.parseInt(faqBatchSize, 10)
    return Number.isFinite(n) && n > 0 ? n : null
  })()

  const faqMutation = useMutation({
    mutationFn: (limit: number | null) => startFaqEnrich({ limit }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["faq-enrich-status"] })
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: ["faq-enrich-status"] })
    },
  })

  const enrichMutation = useMutation({
    mutationFn: () =>
      startShopifyProductEnrich({ skip_already_enriched: true, rebuild_graph: true }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["shopify-sync-status"] })
    },
    onError: () => {
      void queryClient.invalidateQueries({ queryKey: ["shopify-sync-status"] })
    },
  })

  const syncJob = syncStatus?.job
  const faqJob = faqStatus?.job
  const syncRunning = syncJob?.state === "running" || syncMutation.isPending || enrichMutation.isPending
  const faqRunning = faqJob?.state === "running" || faqMutation.isPending
  const anyJobRunning = syncRunning || faqRunning
  const syncMutationError =
    syncMutation.error instanceof Error
      ? syncMutation.error.message
      : enrichMutation.error instanceof Error
        ? enrichMutation.error.message
        : null
  const faqMutationError = faqMutation.error instanceof Error ? faqMutation.error.message : null

  useEffect(() => {
    if (!syncStatus) return
    console.log("[Settings] sync UI", {
      state: syncJob?.state ?? "idle",
      phase: syncJob?.phase,
      resource: syncJob?.current_resource,
      page: syncJob?.progress_page,
      fetched: syncJob?.progress_fetched,
      message: syncJob?.progress_message,
      error: syncJob?.error ?? syncMutationError,
      products: syncStatus.products,
      customers: syncStatus.customers,
      orders: syncStatus.orders,
      option_sets: syncStatus.option_sets,
    })
  }, [syncStatus, syncJob, syncMutationError])

  useEffect(() => {
    if (!faqStatus) return
    console.log("[Settings] FAQ UI", {
      state: faqJob?.state ?? "idle",
      phase: faqJob?.phase,
      message: faqJob?.progress_message,
      current: faqJob?.progress_current,
      total: faqJob?.progress_total,
      enriched: faqJob?.enriched,
      failed: faqJob?.failed_count,
      with_faq: faqStatus.with_faq,
      without_faq: faqStatus.without_faq,
      error: faqJob?.error ?? faqMutationError,
    })
  }, [faqStatus, faqJob, faqMutationError])

  function startResource(resource: SyncResource) {
    console.log("[Settings] click Sync", { resource })
    syncMutation.mutate({
      resources: [resource],
      rebuild_graph: resource === "products",
      fetch_from_api: true,
    })
  }

  function startAll() {
    console.log("[Settings] click Sync all")
    syncMutation.mutate({
      resources: ["products", "customers", "orders", "option_sets"],
      rebuild_graph: true,
      fetch_from_api: true,
    })
  }

  function rebuildFromSQLite() {
    console.log("[Settings] click Rebuild from SQLite")
    syncMutation.mutate({
      resources: ["products", "option_sets"],
      rebuild_graph: true,
      fetch_from_api: false,
    })
  }

  function startProductDetails() {
    console.log("[Settings] click Enrich product details")
    enrichMutation.mutate()
  }

  return (
    <main className="mx-auto w-full max-w-5xl min-w-0 space-y-6 px-4 py-6 sm:px-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">Settings</h2>
          <p className="text-sm text-muted-foreground">
            Sync Shopify resources and generate product FAQs with live progress.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={anyJobRunning}
            onClick={startAll}
            className="gap-1.5"
          >
            {syncRunning ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
            Sync all
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={anyJobRunning || (syncStatus?.products ?? 0) === 0}
            onClick={startProductDetails}
            className="gap-1.5 text-xs"
            title="GET /products/{id} for SQLite rows that still look like list-only records, then rebuild the graph"
          >
            {syncJob?.phase === "enriching" && syncRunning ? (
              <Loader2 className="size-3.5 animate-spin" />
            ) : (
              <FileSearch className="size-3.5" />
            )}
            Enrich product details
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={anyJobRunning}
            onClick={rebuildFromSQLite}
            className="gap-1.5 text-xs"
            title="Rebuild ProductGraph + accessory links from existing SQLite data (no Worxstream API)"
          >
            Rebuild from SQLite
          </Button>
        </div>
      </div>

      {(syncMutationError || (isError && !syncStatus)) && (
        <Alert variant="destructive">
          <AlertTitle>Sync error</AlertTitle>
          <AlertDescription>
            {syncMutationError ??
              (error instanceof Error ? error.message : "Could not load sync status.")}
          </AlertDescription>
        </Alert>
      )}

      {(faqMutationError || (faqIsError && !faqStatus)) && (
        <Alert variant="destructive">
          <AlertTitle>FAQ error</AlertTitle>
          <AlertDescription>
            {faqMutationError ??
              (faqError instanceof Error ? faqError.message : "Could not load FAQ status.")}
          </AlertDescription>
        </Alert>
      )}

      <section className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
        {RESOURCES.map((resource) => {
          const Icon = resource.icon
          const count = syncStatus?.[resource.countKey] ?? 0
          const result = syncJob?.results?.find((item) => item.resource === resource.key)
          const isActive =
            syncRunning &&
            (syncJob?.current_resource === resource.key ||
              (syncMutation.isPending &&
                syncMutation.variables?.resources?.length === 1 &&
                syncMutation.variables.resources[0] === resource.key))

          return (
            <Card key={resource.key} className="shadow-none">
              <CardHeader className="space-y-3 pb-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Icon className="size-4 text-muted-foreground" />
                    <CardTitle className="text-base">{resource.title}</CardTitle>
                  </div>
                  <Badge variant="secondary" className="tabular-nums">
                    {isLoading ? "…" : count.toLocaleString()}
                  </Badge>
                </div>
                <CardDescription className="text-xs leading-relaxed">
                  {resource.description}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                {result && (
                  <p className="text-[11px] text-muted-foreground">
                    Last run: {result.status}
                    {typeof result.fetched === "number"
                      ? ` · fetched ${result.fetched.toLocaleString()}`
                      : ""}
                    {typeof result.details_fetched === "number" && result.details_fetched > 0
                      ? ` · details ${result.details_fetched.toLocaleString()}`
                      : ""}
                  </p>
                )}
                <Button
                  type="button"
                  className="w-full gap-1.5"
                  disabled={anyJobRunning}
                  onClick={() => startResource(resource.key)}
                >
                  {isActive ? (
                    <Loader2 className="size-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="size-3.5" />
                  )}
                  {isActive
                    ? syncJob?.phase === "enriching"
                      ? `Enriching ${resource.title.toLowerCase()}…`
                      : `Syncing ${resource.title.toLowerCase()}…`
                    : `Sync ${resource.title}`}
                </Button>
                {resource.key === "products" && (
                  <Button
                    type="button"
                    variant="outline"
                    className="w-full gap-1.5"
                    disabled={anyJobRunning || count === 0}
                    onClick={startProductDetails}
                    title="Skip list fetch. Call GET /products/{id} for stored products missing detail payloads."
                  >
                    {syncJob?.phase === "enriching" && syncRunning ? (
                      <Loader2 className="size-3.5 animate-spin" />
                    ) : (
                      <FileSearch className="size-3.5" />
                    )}
                    {syncJob?.phase === "enriching" && syncRunning
                      ? "Enriching details…"
                      : "Enrich details"}
                  </Button>
                )}
              </CardContent>
            </Card>
          )
        })}

        <Card className="shadow-none">
          <CardHeader className="space-y-3 pb-3">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <HelpCircle className="size-4 text-muted-foreground" />
                <CardTitle className="text-base">Product FAQs</CardTitle>
              </div>
              <Badge variant="secondary" className="tabular-nums">
                {faqLoading
                  ? "…"
                  : `${(faqStatus?.with_faq ?? 0).toLocaleString()} / ${(faqStatus?.product_count ?? 0).toLocaleString()}`}
              </Badge>
            </div>
            <CardDescription className="text-xs leading-relaxed">
              Generate 5–6 Claude FAQs per active product missing FAQ content (skips Rheem vendor and products that already have FAQs).
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-3">
            {!faqLoading && faqStatus && (
              <p className="text-[11px] text-muted-foreground">
                Pending: {(faqStatus.without_faq ?? 0).toLocaleString()} products
                {faqJob?.state === "completed" && faqJob.enriched
                  ? ` · last run enriched ${faqJob.enriched.toLocaleString()}`
                  : ""}
              </p>
            )}
            <div className="space-y-1">
              <label htmlFor="faq-batch-size" className="text-[11px] text-muted-foreground">
                Batch size (products) — leave empty for all pending
              </label>
              <Input
                id="faq-batch-size"
                type="number"
                min={1}
                inputMode="numeric"
                placeholder="e.g. 50"
                value={faqBatchSize}
                disabled={anyJobRunning}
                onChange={(e) => setFaqBatchSize(e.target.value)}
              />
            </div>
            <Button
              type="button"
              className="w-full gap-1.5"
              disabled={anyJobRunning}
              onClick={() => {
                console.log("[Settings] click Generate FAQs")
                faqMutation.mutate(faqLimit)
              }}
            >
              {faqRunning ? (
                <Loader2 className="size-3.5 animate-spin" />
              ) : (
                <HelpCircle className="size-3.5" />
              )}
              {faqRunning
                ? "Generating FAQs…"
                : faqLimit
                  ? `Generate ${faqLimit.toLocaleString()} FAQs`
                  : "Generate FAQs (all pending)"}
            </Button>
          </CardContent>
        </Card>
      </section>

      <Card className="shadow-none">
        <CardHeader>
          <CardTitle className="text-base">Sync progress</CardTitle>
          <CardDescription className="text-xs">
            Live status from the server job. Polls every few seconds while a sync is running.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={
                syncJob?.state === "failed"
                  ? "destructive"
                  : syncJob?.state === "completed"
                    ? "success"
                    : syncJob?.state === "running"
                      ? "secondary"
                      : "outline"
              }
              className="capitalize"
            >
              {syncJob?.state ?? "idle"}
            </Badge>
            {syncJob?.phase && (
              <Badge variant="outline" className="capitalize">
                {syncJob.phase.replaceAll("_", " ")}
              </Badge>
            )}
            {syncJob?.current_resource && (
              <Badge variant="outline" className="capitalize">
                Current: {syncJob.current_resource}
              </Badge>
            )}
            {syncJob?.graph_rebuilt && <Badge variant="outline">Graph rebuilt</Badge>}
            {syncJob?.progress_message && syncJob.state === "running" && (
              <Badge variant="outline" className="max-w-md truncate">
                {syncJob.progress_message}
              </Badge>
            )}
          </div>

          <div className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
            <p>
              Started: <span className="text-foreground">{formatTime(syncJob?.started_at)}</span>
            </p>
            <p>
              Finished: <span className="text-foreground">{formatTime(syncJob?.finished_at)}</span>
            </p>
            {(syncJob?.progress_fetched ?? 0) > 0 && syncJob?.state === "running" && (
              <p className="sm:col-span-2">
                Progress:{" "}
                <span className="text-foreground">
                  {syncJob.phase === "enriching"
                    ? `${syncJob.progress_fetched?.toLocaleString()} details`
                    : `${syncJob.progress_fetched?.toLocaleString()} records${
                        syncJob.progress_page ? ` (page ${syncJob.progress_page})` : ""
                      }`}
                </span>
              </p>
            )}
            <p className="sm:col-span-2">
              Requested:{" "}
              <span className="text-foreground">
                {(syncJob?.requested_resources?.length
                  ? syncJob.requested_resources
                  : ["products", "customers", "orders", "option_sets"]
                ).join(", ")}
              </span>
            </p>
          </div>

          {syncJob?.error && (
            <Alert variant="destructive">
              <XCircle className="size-4" />
              <AlertTitle>Job failed</AlertTitle>
              <AlertDescription>{syncJob.error}</AlertDescription>
            </Alert>
          )}

          {syncJob?.state === "completed" && !syncJob.error && syncJob.results && syncJob.results.length > 0 && (
            <Alert>
              <CheckCircle2 className="size-4" />
              <AlertTitle>Sync completed</AlertTitle>
              <AlertDescription>
                {syncJob.graph_rebuilt
                  ? "Resources synced and Shopify graph rebuilt."
                  : "Resources synced."}
              </AlertDescription>
            </Alert>
          )}

          {syncJob?.results && syncJob.results.length > 0 ? (
            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full min-w-md text-left text-xs">
                <thead className="border-b bg-muted/40 text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 font-medium">Resource</th>
                    <th className="px-3 py-2 font-medium">Status</th>
                    <th className="px-3 py-2 font-medium">Fetched</th>
                    <th className="px-3 py-2 font-medium">In DB</th>
                    <th className="px-3 py-2 font-medium">Details</th>
                  </tr>
                </thead>
                <tbody>
                  {syncJob.results.map((result) => (
                    <tr key={result.resource} className="border-b last:border-0">
                      <td className="px-3 py-2 capitalize">{result.resource}</td>
                      <td className="px-3 py-2 capitalize">{result.status}</td>
                      <td className="px-3 py-2 tabular-nums">
                        {result.fetched.toLocaleString()}
                      </td>
                      <td className="px-3 py-2 tabular-nums">
                        {result.total_in_db.toLocaleString()}
                      </td>
                      <td className="px-3 py-2 tabular-nums">
                        {(result.details_fetched ?? 0).toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="text-xs text-muted-foreground">
              No sync results yet. Start a sync above.
            </p>
          )}
        </CardContent>
      </Card>

      <Card className="shadow-none">
        <CardHeader>
          <CardTitle className="text-base">FAQ generation progress</CardTitle>
          <CardDescription className="text-xs">
            Claude generates FAQs in the background. Do not run sync jobs at the same time (Neo4j deadlock risk).
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              variant={
                faqJob?.state === "failed"
                  ? "destructive"
                  : faqJob?.state === "completed"
                    ? "success"
                    : faqJob?.state === "running"
                      ? "secondary"
                      : "outline"
              }
              className="capitalize"
            >
              {faqJob?.state ?? "idle"}
            </Badge>
            {faqJob?.phase && (
              <Badge variant="outline" className="capitalize">
                {faqJob.phase.replaceAll("_", " ")}
              </Badge>
            )}
            {faqJob?.progress_message && faqJob.state === "running" && (
              <Badge variant="outline" className="max-w-lg truncate">
                {faqJob.progress_message}
              </Badge>
            )}
          </div>

          <div className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2">
            <p>
              Started: <span className="text-foreground">{formatTime(faqJob?.started_at)}</span>
            </p>
            <p>
              Finished: <span className="text-foreground">{formatTime(faqJob?.finished_at)}</span>
            </p>
            {(faqJob?.progress_total ?? 0) > 0 && (
              <p className="sm:col-span-2">
                Progress:{" "}
                <span className="text-foreground">
                  {faqJob?.progress_current?.toLocaleString()} / {faqJob?.progress_total?.toLocaleString()} products
                </span>
              </p>
            )}
            <p>
              Enriched:{" "}
              <span className="text-foreground">{(faqJob?.enriched ?? 0).toLocaleString()}</span>
            </p>
            <p>
              Failed:{" "}
              <span className="text-foreground">{(faqJob?.failed_count ?? 0).toLocaleString()}</span>
            </p>
            {faqJob && (faqJob.input_tokens ?? 0) + (faqJob.output_tokens ?? 0) > 0 && (
              <FaqCostSummary job={faqJob} pending={faqStatus?.without_faq ?? 0} />
            )}
            <p className="sm:col-span-2">
              Coverage:{" "}
              <span className="text-foreground">
                {(faqStatus?.with_faq ?? faqJob?.with_faq ?? 0).toLocaleString()} /{" "}
                {(faqStatus?.product_count ?? faqJob?.product_count ?? 0).toLocaleString()} products with FAQ
              </span>
            </p>
          </div>

          {faqJob?.error && (
            <Alert variant="destructive">
              <XCircle className="size-4" />
              <AlertTitle>FAQ job failed</AlertTitle>
              <AlertDescription>{faqJob.error}</AlertDescription>
            </Alert>
          )}

          {faqJob?.state === "completed" && !faqJob.error && (
            <Alert>
              <CheckCircle2 className="size-4" />
              <AlertTitle>FAQ generation completed</AlertTitle>
              <AlertDescription>
                Enriched {(faqJob.enriched ?? 0).toLocaleString()} products
                {(faqJob.failed_count ?? 0) > 0
                  ? ` · ${faqJob.failed_count?.toLocaleString()} failed`
                  : ""}
                .
              </AlertDescription>
            </Alert>
          )}

          {faqJob?.state === "completed" && (faqJob.failed_items?.length ?? 0) > 0 && (
            <div className="space-y-2">
              <p className="text-xs font-medium text-foreground">
                Failed SKUs ({faqJob.failed_items?.length.toLocaleString()})
              </p>
              <div className="max-h-48 overflow-y-auto rounded-md border bg-muted/30 p-2">
                <ul className="space-y-1 text-xs text-muted-foreground">
                  {faqJob.failed_items?.map((item) => (
                    <li key={`${item.id}-${item.sku ?? "no-sku"}`}>
                      <span className="font-mono text-foreground">
                        {item.sku || item.id}
                      </span>
                      {item.title ? ` · ${item.title}` : ""}
                      {item.error ? ` — ${item.error}` : ""}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          )}

          {faqJob?.state === "idle" && !faqMutationError && (
            <p className="text-xs text-muted-foreground">
              {(faqStatus?.without_faq ?? 0).toLocaleString()} products still need FAQs. Click Generate FAQs above to start.
            </p>
          )}
        </CardContent>
      </Card>
    </main>
  )
}

function formatUsd(value: number): string {
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`
}

function FaqCostSummary({
  job,
  pending,
}: {
  job: FaqEnrichJobStatus
  pending: number
}) {
  const done = job.enriched ?? 0
  const input = job.input_tokens ?? 0
  const output = job.output_tokens ?? 0
  const cost = job.estimated_cost_usd
  const perProduct = cost != null && done > 0 ? cost / done : null
  const projected = perProduct != null ? perProduct * pending : null
  return (
    <div className="space-y-0.5 sm:col-span-2">
      <p>
        Tokens:{" "}
        <span className="text-foreground">
          {input.toLocaleString()} in · {output.toLocaleString()} out
          {done > 0 ? ` (~${Math.round(input / done)} in / ${Math.round(output / done)} out per product)` : ""}
        </span>
      </p>
      <p>
        Cost{job.model ? ` (${job.model})` : ""}:{" "}
        <span className="text-foreground">
          {cost == null ? "n/a — price unknown for this model" : formatUsd(cost)}
          {perProduct != null ? ` · ${formatUsd(perProduct)}/product` : ""}
        </span>
      </p>
      {projected != null && pending > 0 && (
        <p>
          Projected for {pending.toLocaleString()} pending:{" "}
          <span className="text-foreground">
            {formatUsd(projected)} standard · {formatUsd(projected / 2)} via Batch API
          </span>
        </p>
      )}
    </div>
  )
}
