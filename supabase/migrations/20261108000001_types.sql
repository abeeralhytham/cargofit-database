-- CARGOFIT migration: enum types.
-- Section 1 of the Phase 1 schema, plus the original file preamble
-- (the source has no CREATE EXTENSION statement).
-- Defines user_role, account_status, trip_status, request_status,
-- offer_status, and dimension_source ('estimated' is reserved for Phase 2).
-- Use cases: every later table. Business rule BR-01 starts here:
-- a role is customer, carrier, or admin.
-- Original schema text follows.
-- =====================================================================
-- CARGOFIT – Database schema (Phase 1 MVP)
-- Target: Supabase (PostgreSQL 15+)
-- Run once in: Supabase Dashboard → SQL Editor → New query → Run
--
-- Contents
--   1. Types
--   2. Tables
--   3. Helper functions
--   4. Triggers (validation + automatic status changes)
--   5. RPC functions called by the app (one per business action)
--   6. Row Level Security (who can see / change what)
--   7. Privileges
--
-- Use-case mapping is noted as (UC-xx) next to each part.
-- Units: cm, kg, m³, SAR.
-- =====================================================================


-- =====================================================================
-- 1. TYPES
-- =====================================================================
create type user_role        as enum ('customer', 'carrier', 'admin');
create type account_status   as enum ('active', 'suspended');
create type trip_status      as enum ('active', 'completed', 'cancelled');
create type request_status   as enum ('open', 'offered', 'confirmed', 'picked_up',
                                      'in_transit', 'delivered', 'cancelled');
create type offer_status     as enum ('pending', 'accepted', 'rejected', 'withdrawn');
create type dimension_source as enum ('manual', 'estimated');   -- 'estimated' is for Phase 2


