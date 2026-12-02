-- Test incidents from Elementary, keyed by test unique_id (docglow routes them to models): a run of consecutive failing runs of one test.
-- Output: one JSON document (see docglow.generator.incidents). Read-only; run as the dbt role.
-- Open incident = last run of the test is still fail/error; resolved_at = day of the first later run that did not fail.
with runs as (
    select
        model_unique_id,
        test_unique_id,
        coalesce(column_name, '') as column_name,
        detected_at::date as day,
        -- worst status of the day: fail/error beat everything else
        case when bool_or(status in ('fail', 'error')) then
            case when bool_or(status = 'error') then 'error' else 'fail' end
        else 'ok' end as status,
        max(left(test_results_description, 300)) filter (where status in ('fail', 'error')) as message
    from dbt_prod_elementary.elementary_test_results
    where status in ('pass', 'fail', 'error', 'warn')
      and detected_at >= now() - interval '90 days'
    group by 1, 2, 3, 4
),
numbered as (
    select *,
        row_number() over (partition by test_unique_id, column_name order by day) as rn,
        row_number() over (partition by test_unique_id, column_name, (status = 'ok') order by day) as rn_same
    from runs
),
islands as (
    select model_unique_id, test_unique_id, column_name,
        min(day) as first_failed_at, max(day) as last_failed_at,
        count(*) as runs_failing,
        max(rn) as last_rn,
        (array_agg(status order by day desc))[1] as status,
        (array_agg(message order by day desc))[1] as message
    from numbered
    where status <> 'ok'
    group by model_unique_id, test_unique_id, column_name, (rn - rn_same)
),
final as (
    select i.*,
        (select min(n.day) from numbered n
          where n.test_unique_id = i.test_unique_id and n.column_name = i.column_name and n.rn = i.last_rn + 1) as resolved_at
    from islands i
)
select json_build_object(
    'generated_at', to_char(now() at time zone 'utc', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
    'dropped_stale', (select count(*) from final where resolved_at is null and last_failed_at < current_date - 7),
    'tests', coalesce((
        select json_object_agg(test_unique_id, items)
        from (
            select test_unique_id, json_agg(json_build_object(
                'column_name', nullif(column_name, ''),
                'status', status,
                'first_failed_at', first_failed_at,
                'last_failed_at', last_failed_at,
                'days_failing', (last_failed_at - first_failed_at) + 1,
                'resolved_at', resolved_at,
                'message', message
            ) order by last_failed_at desc) as items
            -- an unresolved incident whose test has not run for 7+ days is a test that stopped running, not an open failure
            from final where not (resolved_at is null and last_failed_at < current_date - 7)
            group by test_unique_id
        ) t
    ), '{}'::json)
);
