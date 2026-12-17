-- ============================================================
-- Radar de Passagens — schema do Supabase
-- Cole no Supabase: SQL Editor > New query > Run
-- ============================================================

create table if not exists public.historico_voos (
    id             bigint generated always as identity primary key,
    created_at     timestamptz not null default now(),
    origem         text not null,
    destino        text not null,
    data_ida       text not null,
    data_volta     text,
    adultos        int  not null default 1,
    criancas       int  not null default 0,
    companhia      text,
    paradas        int,
    duracao        text,
    preco_brl      numeric(12, 2) not null,
    url_referencia text
);

-- Consultas do app: histórico por rota em ordem cronológica
create index if not exists idx_historico_rota_data
    on public.historico_voos (origem, destino, created_at);

-- ------------------------------------------------------------
-- Segurança (RLS)
-- O app usa a chave anon/publishable. As políticas abaixo
-- liberam leitura e inserção (sem update/delete) para ela.
-- ------------------------------------------------------------
alter table public.historico_voos enable row level security;

-- Projetos novos não expõem tabelas automaticamente à API: conceder explicitamente.
grant select, insert on public.historico_voos to anon, authenticated;

drop policy if exists "leitura publica" on public.historico_voos;
create policy "leitura publica"
    on public.historico_voos for select
    to anon, authenticated
    using (true);

drop policy if exists "insercao publica" on public.historico_voos;
create policy "insercao publica"
    on public.historico_voos for insert
    to anon, authenticated
    with check (preco_brl > 0);
