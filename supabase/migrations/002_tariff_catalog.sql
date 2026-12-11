insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values ('bank-tariffs', 'bank-tariffs', false, 10485760, array['application/pdf']);

create table public.bank_tariff_documents (
  sha256 text not null check (sha256 ~ '^[0-9a-f]{64}$'),
  provider text not null check (provider in ('local', 'llamaparse')),
  pdf_path text generated always as (sha256 || '.pdf') stored,
  markdown text not null check (length(btrim(markdown)) > 0),
  parser_job_id text,
  primary key (sha256, provider)
);

create table public.bank_tariff_references (
  id uuid primary key default gen_random_uuid(),
  bank_name text not null,
  bank_key text not null,
  country text not null,
  country_key text not null,
  effective_month date not null check (extract(day from effective_month) = 1),
  source_url text,
  provenance text not null,
  sha256 text not null,
  provider text not null,
  created_at timestamptz not null default now(),
  foreign key (sha256, provider) references public.bank_tariff_documents (sha256, provider),
  unique (country_key, bank_key, effective_month, sha256, provider)
);

create index bank_tariff_references_lookup_idx
  on public.bank_tariff_references
     (country_key, bank_key, effective_month desc, created_at desc, id desc);

alter table public.bank_tariff_documents enable row level security;
alter table public.bank_tariff_references enable row level security;
revoke all on public.bank_tariff_documents, public.bank_tariff_references
  from public, anon, authenticated;
grant select, insert on public.bank_tariff_documents, public.bank_tariff_references
  to service_role;

-- Also block direct PDF access if the project already has broad Storage policies.
create policy bank_tariffs_backend_only on storage.objects
  as restrictive for all to anon, authenticated
  using (bucket_id <> 'bank-tariffs')
  with check (bucket_id <> 'bank-tariffs');

create function public.find_bank_tariffs(
  requested_country text, requested_bank text, requested_month date, max_results integer
)
returns table (
  id uuid, bank_name text, bank_key text, effective_month date,
  source_url text, provenance text, markdown text
)
language sql stable security invoker set search_path = ''
as $$
  select latest.id, latest.bank_name, latest.bank_key, latest.effective_month,
         latest.source_url, latest.provenance, docs.markdown
  from (
    select distinct on (r.country_key, r.bank_key) r.*
    from public.bank_tariff_references r
    where (requested_country is null or r.country_key = requested_country)
      and (requested_bank is null or r.bank_key = requested_bank)
      and case when requested_month is not null then r.effective_month = requested_month
               else r.effective_month <= date_trunc('month', now() at time zone 'America/Guayaquil')::date
          end
    order by r.country_key, r.bank_key, r.effective_month desc, r.created_at desc, r.id desc
  ) latest
  join public.bank_tariff_documents docs using (sha256, provider)
  order by latest.effective_month desc, latest.created_at desc, latest.id desc
  limit least(greatest(max_results, 1), 15)
$$;

revoke all on function public.find_bank_tariffs(text, text, date, integer)
  from public, anon, authenticated;
grant execute on function public.find_bank_tariffs(text, text, date, integer) to service_role;
