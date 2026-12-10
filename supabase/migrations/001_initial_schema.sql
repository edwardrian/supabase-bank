-- =============================================================================
-- 001_initial_schema.sql
-- Esquema inicial para Asistente Bancario:
--   - Autenticación: Supabase Auth (Magic Link -> auth.users)
--   - Seguridad dual-key:
--       * Publishable Key (frontend, rol `authenticated`): solo SELECT + Realtime (con RLS)
--       * Secret Key (backend FastAPI, `service_role`): todas las escrituras del pipeline
--   - Realtime: habilitado en `conversations`, `messages` y `scraped_pages`
-- =============================================================================

-- Función helper para actualizar `updated_at` automáticamente (SECURITY INVOKER)
create or replace function public.set_updated_at()
returns trigger
language plpgsql
security invoker
set search_path = ''
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

-- -----------------------------------------------------------------------------
-- 1. Conversaciones (con memoria persistente resumida `summary`)
-- -----------------------------------------------------------------------------
create table if not exists public.conversations (
  id          uuid primary key default gen_random_uuid(),
  user_id     uuid not null references auth.users (id) on delete cascade,
  title       text not null default 'Nueva consulta bancaria',
  summary     text not null default '',
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now()
);

create index if not exists conversations_user_id_updated_at_idx
  on public.conversations (user_id, updated_at desc);

drop trigger if exists conversations_set_updated_at on public.conversations;
create trigger conversations_set_updated_at
  before update on public.conversations
  for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- 2. Mensajes y progreso en tiempo real del grafo LangGraph
-- -----------------------------------------------------------------------------
create table if not exists public.messages (
  id                  uuid primary key default gen_random_uuid(),
  conversation_id     uuid not null references public.conversations (id) on delete cascade,
  user_id             uuid not null references auth.users (id) on delete cascade,
  role                text not null check (role in ('user', 'assistant')),
  content             text not null default '',
  status              text not null default 'pending'
                      check (status in (
                        'pending',
                        'refining',
                        'searching',
                        'scraping',
                        'analyzing',
                        'evaluating',
                        'completed',
                        'failed'
                      )),
  status_detail       text,
  refined_query       jsonb,
  extracted_data      jsonb,
  evaluation_feedback jsonb,
  langsmith_run_id    uuid,
  error_message       text,
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now()
);

create index if not exists messages_conversation_id_created_at_idx
  on public.messages (conversation_id, created_at asc);

create index if not exists messages_user_id_idx
  on public.messages (user_id);

drop trigger if exists messages_set_updated_at on public.messages;
create trigger messages_set_updated_at
  before update on public.messages
  for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- 3. Páginas scrapeadas por Crawl4AI (trazabilidad + caché)
-- -----------------------------------------------------------------------------
create table if not exists public.scraped_pages (
  id              uuid primary key default gen_random_uuid(),
  message_id      uuid not null references public.messages (id) on delete cascade,
  user_id         uuid not null references auth.users (id) on delete cascade,
  url             text not null,
  bank_name       text,
  raw_markdown    text,
  extracted_json  jsonb,
  scrape_status   text not null check (scrape_status in ('success', 'failed', 'cached')),
  error_message   text,
  scraped_at      timestamptz not null default now()
);

create index if not exists scraped_pages_message_id_idx
  on public.scraped_pages (message_id);

create index if not exists scraped_pages_user_id_idx
  on public.scraped_pages (user_id);

create index if not exists scraped_pages_url_scraped_at_idx
  on public.scraped_pages (url, scraped_at desc);

-- -----------------------------------------------------------------------------
-- 4. Feedback explícito del usuario (sincronizado con LangSmith vía run_id)
-- -----------------------------------------------------------------------------
create table if not exists public.message_feedback (
  id          uuid primary key default gen_random_uuid(),
  message_id  uuid not null references public.messages (id) on delete cascade,
  user_id     uuid not null references auth.users (id) on delete cascade,
  score       smallint not null check (score in (-1, 1)),
  comment     text,
  created_at  timestamptz not null default now(),
  updated_at  timestamptz not null default now(),
  unique (message_id, user_id)
);

create index if not exists message_feedback_message_id_idx
  on public.message_feedback (message_id);

create index if not exists message_feedback_user_id_idx
  on public.message_feedback (user_id);

drop trigger if exists message_feedback_set_updated_at on public.message_feedback;
create trigger message_feedback_set_updated_at
  before update on public.message_feedback
  for each row execute function public.set_updated_at();

-- -----------------------------------------------------------------------------
-- 5. Row Level Security (RLS) y permisos explícitos
--    El rol `anon` no accede a ninguna tabla de negocio.
--    El rol `authenticated` solo tiene SELECT (recibir datos + Realtime).
--    Las escrituras las realiza el backend FastAPI con la Secret Key (`service_role`).
-- -----------------------------------------------------------------------------
revoke all on public.conversations, public.messages, public.scraped_pages, public.message_feedback from anon;
revoke all on public.conversations, public.messages, public.scraped_pages, public.message_feedback from authenticated;

grant select on public.conversations, public.messages, public.scraped_pages, public.message_feedback to authenticated;

alter table public.conversations enable row level security;
alter table public.messages enable row level security;
alter table public.scraped_pages enable row level security;
alter table public.message_feedback enable row level security;

drop policy if exists "conversations_select_own" on public.conversations;
create policy "conversations_select_own"
  on public.conversations
  for select
  to authenticated
  using ((select auth.uid()) = user_id);

drop policy if exists "messages_select_own" on public.messages;
create policy "messages_select_own"
  on public.messages
  for select
  to authenticated
  using ((select auth.uid()) = user_id);

drop policy if exists "scraped_pages_select_own" on public.scraped_pages;
create policy "scraped_pages_select_own"
  on public.scraped_pages
  for select
  to authenticated
  using ((select auth.uid()) = user_id);

drop policy if exists "message_feedback_select_own" on public.message_feedback;
create policy "message_feedback_select_own"
  on public.message_feedback
  for select
  to authenticated
  using ((select auth.uid()) = user_id);

-- -----------------------------------------------------------------------------
-- 6. Supabase Realtime
-- -----------------------------------------------------------------------------
alter table public.conversations replica identity full;
alter table public.messages replica identity full;
alter table public.scraped_pages replica identity full;

do $$
begin
  if not exists (
    select 1 from pg_publication_tables
    where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'conversations'
  ) then
    alter publication supabase_realtime add table public.conversations;
  end if;

  if not exists (
    select 1 from pg_publication_tables
    where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'messages'
  ) then
    alter publication supabase_realtime add table public.messages;
  end if;

  if not exists (
    select 1 from pg_publication_tables
    where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = 'scraped_pages'
  ) then
    alter publication supabase_realtime add table public.scraped_pages;
  end if;
end;
$$;
