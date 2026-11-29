"use client";

import Link from "next/link";
import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Loader2, Lock, MessageSquare, RefreshCw, Send, Sparkles, UserRoundCheck } from "lucide-react";
import { toast } from "sonner";

import { Field, InfoRow, Owner } from "@/components/crm/bits";
import { Breadcrumb, DetailError, DetailSkeleton } from "@/components/crm/detail-parts";
import { TICKET_STATUS_LABELS, TicketStatusBadge } from "@/components/crm/ticket-bits";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { NativeSelect, NativeSelectOption } from "@/components/ui/native-select";
import { Textarea } from "@/components/ui/textarea";
import { ApiError, apiFetch } from "@/lib/api";
import { formatCode, formatDateTime } from "@/lib/format";
import type { TicketStatus } from "@/lib/portal";
import { useAssignableUsers } from "@/lib/queries";
import type { TicketAssist, TicketDetail as Detail } from "@/lib/tickets";
import { cn } from "@/lib/utils";

export function TicketDetail({ id }: { id: string }) {
  const queryClient = useQueryClient();
  const [internal, setInternal] = useState(false);
  const [body, setBody] = useState("");
  const { data: ticket, error } = useQuery({
    queryKey: ["tickets", id],
    queryFn: () => apiFetch<Detail>(`/tickets/${id}`),
    refetchInterval: 30_000,
  });

  function accept(saved: Detail) {
    queryClient.setQueryData(["tickets", id], saved);
    void queryClient.invalidateQueries({ queryKey: ["tickets", "list"] });
    void queryClient.invalidateQueries({ queryKey: ["tickets", "count"] });
  }

  async function setStatus(status: TicketStatus) {
    try {
      accept(await apiFetch<Detail>(`/tickets/${id}/status`, { method: "POST", body: JSON.stringify({ status }) }));
      toast.success(status === "closed" ? "تیکت بسته شد و به مشتری خبر داده شد." : "وضعیت تغییر کرد.");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "انجام نشد.");
    }
  }

  if (error) return <DetailError error={error} />;
  if (!ticket) return <DetailSkeleton />;

  return (
    <>
      <Breadcrumb href="/tickets" label="تیکت‌ها" current={`شماره ${formatCode(ticket.number)}`} />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-2xl font-bold tracking-tight">{ticket.subject}</h1>
          <TicketStatusBadge status={ticket.status} />
        </div>
        <div className="flex flex-wrap gap-2">
          {ticket.status !== "closed" ? (
            <Button variant="outline" onClick={() => void setStatus("closed")}>
              بستن تیکت
            </Button>
          ) : (
            <Button variant="outline" onClick={() => void setStatus("in_progress")}>
              بازگشایی
            </Button>
          )}
        </div>
      </div>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <div className="space-y-4">
          <ol className="space-y-3" aria-label="گفت‌وگو و یادداشت‌ها">
            {ticket.messages.map((m) => (
              <li key={m.id} className={cn("flex", m.from_customer ? "justify-start" : "justify-end")}>
                <div
                  className={cn(
                    "max-w-[85%] rounded-2xl px-4 py-3 text-sm leading-7",
                    m.internal
                      ? "rounded-se-sm border border-dashed border-amber-300 bg-amber-50 text-amber-950"
                      : m.from_customer
                        ? "rounded-ss-sm bg-card ring-1 ring-border"
                        : "rounded-se-sm bg-accent text-accent-foreground",
                  )}
                >
                  <p className="mb-1 flex items-center gap-1.5 text-xs font-medium opacity-80">
                    {m.internal ? <Lock className="size-3" aria-hidden /> : null}
                    {m.internal ? "یادداشت داخلی — " : m.from_customer ? "مشتری — " : ""}
                    {m.author} · {formatDateTime(m.created_at)}
                  </p>
                  <p className="whitespace-pre-wrap break-words">{m.body}</p>
                </div>
              </li>
            ))}
          </ol>
          <ReplyBox ticket={ticket} onSaved={accept} internal={internal} setInternal={setInternal} body={body} setBody={setBody} />
        </div>
        <div className="space-y-4">
        <AssistCard
          ticketId={ticket.id}
          version={ticket.version}
          onUse={(draft) => {
            setInternal(false);
            setBody(draft);
            document.getElementById("ticket-reply")?.focus();
          }}
        />
        <Card className="h-fit">
          <CardHeader>
            <CardTitle>جزئیات</CardTitle>
          </CardHeader>
          <CardContent className="space-y-1">
            <InfoRow icon={<MessageSquare className="size-4" />} label="مشتری">
              <Link href={`/customers/${ticket.customer.id}`} className="text-primary hover:underline">
                {ticket.customer.full_name}
              </Link>
            </InfoRow>
            <InfoRow icon={<UserRoundCheck className="size-4" />} label="مسئول">
              {ticket.assignee ? <Owner user={ticket.assignee} /> : "بدون مسئول"}
            </InfoRow>
            <p className="pt-2 text-xs text-muted-foreground">
              شماره پیگیری {formatCode(ticket.number)} · {ticket.opened_by_customer ? "ثبت از پنل مشتری" : `ثبت توسط ${ticket.opened_by_user?.full_name ?? "کارکنان"}`} ·{" "}
              {formatDateTime(ticket.created_at)}
            </p>
            {ticket.can_manage ? <AssignDialog ticket={ticket} onSaved={accept} /> : null}
          </CardContent>
        </Card>
        </div>
      </div>
    </>
  );
}

function ReplyBox({
  ticket,
  onSaved,
  internal,
  setInternal,
  body,
  setBody,
}: {
  ticket: Detail;
  onSaved: (t: Detail) => void;
  internal: boolean;
  setInternal: (v: boolean) => void;
  body: string;
  setBody: (v: string) => void;
}) {
  const [status, setStatus] = useState<TicketStatus | "">("");
  const [pending, setPending] = useState(false);

  async function send() {
    setPending(true);
    try {
      const saved = await apiFetch<Detail>(`/tickets/${ticket.id}/messages`, {
        method: "POST",
        body: JSON.stringify({ body: body.trim(), internal, status: status || null }),
      });
      onSaved(saved);
      setBody("");
      setStatus("");
      toast.success(internal ? "یادداشت داخلی ثبت شد." : "پاسخ ارسال شد و به مشتری خبر داده شد.");
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "ارسال انجام نشد.");
    } finally {
      setPending(false);
    }
  }

  return (
    <Card className={cn(internal && "border-amber-300 bg-amber-50/40")}>
      <CardContent className="space-y-3">
        <div role="radiogroup" aria-label="نوع پیام" className="flex gap-1 rounded-lg border bg-card p-1 text-sm w-fit">
          {(
            [
              [false, "پاسخ به مشتری"],
              [true, "یادداشت داخلی"],
            ] as const
          ).map(([value, label]) => (
            <button
              key={label}
              type="button"
              role="radio"
              aria-checked={internal === value}
              onClick={() => setInternal(value)}
              className={cn("rounded-md px-3 py-1.5", internal === value ? "bg-accent font-medium text-accent-foreground" : "text-muted-foreground hover:bg-muted")}
            >
              {label}
            </button>
          ))}
        </div>
        <Textarea
          id="ticket-reply"
          aria-label={internal ? "یادداشت داخلی" : "پاسخ به مشتری"}
          rows={4}
          maxLength={5000}
          value={body}
          onChange={(e) => setBody(e.target.value)}
          placeholder={internal ? "فقط کارکنان می‌بینند؛ برای مشتری نمایش داده نمی‌شود." : "مشتری این پاسخ را در پنل خود می‌بیند."}
        />
        <div className="flex flex-wrap items-end justify-between gap-3">
          <Field label="وضعیت پس از ارسال" htmlFor="reply-status">
            <NativeSelect id="reply-status" value={status} onChange={(e) => setStatus(e.target.value as TicketStatus | "")}>
              <NativeSelectOption value="">{internal ? "بدون تغییر" : "منتظر پاسخ مشتری (پیش‌فرض)"}</NativeSelectOption>
              {(Object.entries(TICKET_STATUS_LABELS) as [TicketStatus, string][]).map(([value, label]) => (
                <NativeSelectOption key={value} value={value}>
                  {label}
                </NativeSelectOption>
              ))}
            </NativeSelect>
          </Field>
          <Button onClick={() => void send()} disabled={pending || body.trim().length < 2}>
            {pending ? <Loader2 className="animate-spin" aria-hidden /> : internal ? <Lock aria-hidden /> : <Send aria-hidden />}
            {internal ? "ثبت یادداشت" : "ارسال پاسخ"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function AssignDialog({ ticket, onSaved }: { ticket: Detail; onSaved: (t: Detail) => void }) {
  const { data: users = [] } = useAssignableUsers();
  const [open, setOpen] = useState(false);
  const [userId, setUserId] = useState(ticket.assignee?.id ?? "");
  const [pending, setPending] = useState(false);

  async function save() {
    setPending(true);
    try {
      onSaved(await apiFetch<Detail>(`/tickets/${ticket.id}/assign`, { method: "POST", body: JSON.stringify({ user_id: userId }) }));
      toast.success("تیکت واگذار شد.");
      setOpen(false);
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "واگذاری انجام نشد.");
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger
        render={
          <Button variant="outline" size="sm" className="mt-3 w-full">
            <UserRoundCheck aria-hidden />
            واگذاری
          </Button>
        }
      />
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>واگذاری تیکت شماره {formatCode(ticket.number)}</DialogTitle>
          <DialogDescription>به یکی از کاربران دامنه شما.</DialogDescription>
        </DialogHeader>
        <Field label="مسئول" htmlFor="assign-user">
          <NativeSelect id="assign-user" className="w-full" value={userId} onChange={(e) => setUserId(e.target.value)}>
            <NativeSelectOption value="">انتخاب کنید</NativeSelectOption>
            {users.map((u) => (
              <NativeSelectOption key={u.id} value={u.id}>
                {u.full_name}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </Field>
        <DialogFooter>
          <Button onClick={() => void save()} disabled={pending || !userId || userId === ticket.assignee?.id}>
            {pending ? <Loader2 className="animate-spin" aria-hidden /> : null}
            واگذاری
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/**
 * Summary and draft reply from the self-hosted model. Only a suggestion: «استفاده در پاسخ»
 * copies the draft into the reply box, where staff edit it and send it themselves.
 */
function AssistCard({ ticketId, version, onUse }: { ticketId: string; version: number; onUse: (draft: string) => void }) {
  const queryClient = useQueryClient();
  const key = ["tickets", ticketId, "assist", version];
  const { data } = useQuery({
    queryKey: key,
    queryFn: () => apiFetch<TicketAssist>(`/tickets/${ticketId}/assist`),
    refetchInterval: (q) => (q.state.data?.status === "pending" || q.state.data?.status === "running" ? 2000 : false),
  });
  const [asking, setAsking] = useState(false);

  if (!data?.enabled) return null;
  const working = data.status === "pending" || data.status === "running";

  async function ask() {
    setAsking(true);
    try {
      queryClient.setQueryData(key, await apiFetch<TicketAssist>(`/tickets/${ticketId}/assist`, { method: "POST" }));
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : "درخواست انجام نشد.");
    } finally {
      setAsking(false);
    }
  }

  return (
    <Card className="h-fit" aria-busy={working}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Sparkles className="size-5 text-primary" aria-hidden />
          دستیار پاسخ
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        {working ? (
          <p className="flex items-center gap-2 text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" aria-hidden />
            مدل در حال خواندن گفت‌وگو است…
          </p>
        ) : data.status === "failed" ? (
          <p className="text-destructive" role="alert">
            {data.error ?? "ساخت پیشنهاد انجام نشد."}
          </p>
        ) : data.status === "ready" ? (
          <>
            {data.stale ? <p className="rounded-md bg-amber-50 px-2 py-1 text-amber-900">پس از این پیشنهاد پیام تازه‌ای ثبت شده است.</p> : null}
            <div>
              <p className="mb-1 font-medium">خلاصه</p>
              <p className="leading-7 whitespace-pre-wrap text-muted-foreground">{data.summary}</p>
            </div>
            <div>
              <p className="mb-1 font-medium">پیش‌نویس پاسخ</p>
              <p className="rounded-lg bg-muted px-3 py-2 leading-7 whitespace-pre-wrap">{data.draft}</p>
            </div>
            <Button size="sm" className="w-full" onClick={() => data.draft && onUse(data.draft)}>
              <Copy aria-hidden />
              استفاده در پاسخ
            </Button>
            <p className="text-xs text-muted-foreground">پیش‌نویس ماشینی است؛ پیش از ارسال بخوانید و اصلاح کنید.</p>
          </>
        ) : (
          <p className="text-muted-foreground">خلاصه گفت‌وگو و پیش‌نویس پاسخ با مدل محلی؛ داده از سرور خارج نمی‌شود.</p>
        )}
        {!working ? (
          <Button variant="outline" size="sm" className="w-full" onClick={() => void ask()} disabled={asking}>
            {asking ? <Loader2 className="animate-spin" aria-hidden /> : data.status ? <RefreshCw aria-hidden /> : <Sparkles aria-hidden />}
            {data.status ? "ساخت دوباره" : "خلاصه و پیش‌نویس"}
          </Button>
        ) : null}
      </CardContent>
    </Card>
  );
}
