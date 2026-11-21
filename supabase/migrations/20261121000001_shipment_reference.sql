-- CARGOFIT migration: human-readable shipment reference.
-- Do not edit the earlier migrations. This file adds shipment_requests.ref_no.
--
-- The database assigns the number. Existing rows are numbered when the
-- column is added. Apps display it as CF- followed by ref_no zero-padded
-- to 6 digits (CF-000123). A number with more than 6 digits is shown in full.
--
-- Privileges: 20261108000007_privileges.sql leaves authenticated with
-- table-level SELECT on shipment_requests, and revokes table-level INSERT
-- and UPDATE before granting those only on named columns. A new column is
-- included in that SELECT, and policy "requests: read" already applies to
-- every column, so no column grant is added. ref_no is not in the INSERT
-- or UPDATE lists, so authenticated cannot write it. GENERATED ALWAYS also
-- rejects a supplied value. The identity sequence is revoked from anon,
-- authenticated, and public. An insert still receives the next number,
-- because an identity column does not need privileges on its sequence.
-- =====================================================================

alter table public.shipment_requests
  add column ref_no bigint generated always as identity unique not null;

revoke all on sequence public.shipment_requests_ref_no_seq
  from anon, authenticated, public;

comment on column public.shipment_requests.ref_no is
  'Database-assigned shipment number. Display as CF- plus ref_no zero-padded to 6 digits (CF-000123).';
