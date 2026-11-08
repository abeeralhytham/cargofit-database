-- CARGOFIT migration: tables and indexes.
-- Profiles (UC-01), vehicles (UC-08), trips (UC-09), shipment requests
-- (UC-03, UC-04), packages (UC-03), offers (UC-05, UC-06, UC-12),
-- and status history (UC-07, UC-13).
-- Checks: origin city differs from destination, arrival is on or after
-- departure, pickup address differs from destination address, and
-- dimensions and weights are positive. One pending offer per carrier
-- per request (UC-12 alternative 4a).
-- Original schema text follows.
-- =====================================================================
-- 2. TABLES
-- =====================================================================

-- One row per user; created automatically on sign-up (UC-01).
create table public.profiles (
  id              uuid primary key references auth.users (id) on delete cascade,
  full_name       text not null default '',
  phone           text not null default '',
  role            user_role not null,
  account_status  account_status not null default 'active',
  created_at      timestamptz not null default now()
);

-- Carrier vehicles (UC-08).
create table public.vehicles (
  id               uuid primary key default gen_random_uuid(),
  carrier_id       uuid not null references public.profiles (id) on delete cascade,
  vehicle_type     text not null,
  plate_number     text not null unique,
  cargo_length_cm  numeric(7,1) not null check (cargo_length_cm > 0),
  cargo_width_cm   numeric(7,1) not null check (cargo_width_cm  > 0),
  cargo_height_cm  numeric(7,1) not null check (cargo_height_cm > 0),
  max_payload_kg   numeric(8,1) not null check (max_payload_kg  > 0),
  created_at       timestamptz not null default now()
);

-- Planned trips with remaining capacity (UC-09).
create table public.trips (
  id                   uuid primary key default gen_random_uuid(),
  carrier_id           uuid not null references public.profiles (id) on delete cascade,
  vehicle_id           uuid not null references public.vehicles (id) on delete restrict,
  origin_city          text not null,
  destination_city     text not null,
  departure_date       date not null,
  arrival_date         date not null,
  available_weight_kg  numeric(8,1) not null check (available_weight_kg >= 0),
  available_volume_m3  numeric(8,3) not null check (available_volume_m3 >= 0),
  status               trip_status not null default 'active',
  created_at           timestamptz not null default now(),
  check (arrival_date >= departure_date),
  check (origin_city <> destination_city)
);

-- Shipment requests posted by customers (UC-03, UC-04).
create table public.shipment_requests (
  id                     uuid primary key default gen_random_uuid(),
  customer_id            uuid not null references public.profiles (id) on delete cascade,
  pickup_address         text not null,
  pickup_city            text not null,
  pickup_lat             double precision,
  pickup_lng             double precision,
  destination_address    text not null,
  destination_city       text not null,
  destination_lat        double precision,
  destination_lng        double precision,
  preferred_pickup_date  date not null,
  status                 request_status not null default 'open',
  accepted_offer_id      uuid,                       -- set by accept_offer (UC-06)
  cancel_reason          text,
  cancelled_by           uuid references public.profiles (id),
  created_at             timestamptz not null default now(),
  updated_at             timestamptz not null default now(),
  check (pickup_address <> destination_address)
);

-- Packages inside a request (one request → many packages) (UC-03).
create table public.packages (
  id                uuid primary key default gen_random_uuid(),
  request_id        uuid not null references public.shipment_requests (id) on delete cascade,
  description       text,
  length_cm         numeric(7,1) not null check (length_cm > 0),
  width_cm          numeric(7,1) not null check (width_cm  > 0),
  height_cm         numeric(7,1) not null check (height_cm > 0),
  weight_kg         numeric(8,1) not null check (weight_kg > 0),
  quantity          integer      not null default 1 check (quantity >= 1),
  dimension_source  dimension_source not null default 'manual',
  created_at        timestamptz not null default now()
);

-- Carrier offers on requests (UC-12, UC-05, UC-06).
create table public.offers (
  id                  uuid primary key default gen_random_uuid(),
  request_id          uuid not null references public.shipment_requests (id) on delete cascade,
  carrier_id          uuid not null references public.profiles (id) on delete cascade,
  trip_id             uuid not null references public.trips (id) on delete cascade,
  price_sar           numeric(10,2) not null check (price_sar > 0),
  proposed_pickup_at  timestamptz not null,
  status              offer_status not null default 'pending',
  created_at          timestamptz not null default now(),
  updated_at          timestamptz not null default now()
);

-- A carrier can have only one pending offer per request (UC-12 alt 4a).
create unique index one_pending_offer_per_carrier
  on public.offers (request_id, carrier_id) where status = 'pending';

alter table public.shipment_requests
  add constraint shipment_requests_accepted_offer_fk
  foreign key (accepted_offer_id) references public.offers (id);

-- Every status change with time and user (UC-07, UC-13).
create table public.status_history (
  id          bigint generated always as identity primary key,
  request_id  uuid not null references public.shipment_requests (id) on delete cascade,
  status      request_status not null,
  changed_by  uuid references public.profiles (id),
  note        text,
  changed_at  timestamptz not null default now()
);

create index on public.vehicles (carrier_id);
create index on public.trips (carrier_id);
create index on public.shipment_requests (customer_id);
create index on public.shipment_requests (status);
create index on public.packages (request_id);
create index on public.offers (request_id);
create index on public.offers (carrier_id);
create index on public.status_history (request_id);


