"""Bounded safe SQLite projections for MCP inventory, with no artifact or device data."""


class MCPCatalogMixin:
    """Extends the coverage facade with indexed read-only inventory queries."""

    def mcp_cycles(self, user_id, admin, filters, position, limit):
        """Applies visibility and filters in SQL before stable keyset pagination."""
        where=[]; args=[]
        if not admin:
            where.append('EXISTS (SELECT 1 FROM cycle_submitters s WHERE s.cycle_id=c.id AND s.user_id=?)')
            args.append(user_id)
        for field in ('project','mr_iid','status'):
            if field in filters:
                where.append('c.'+field+'=?'); args.append(filters[field])
        for field,operator in (('updated_after','>='),('updated_before','<=')):
            if field in filters:
                where.append('c.updated_at'+operator+'?'); args.append(filters[field])
        if position:
            where.append('(c.updated_at,c.id)<(?,?)'); args.extend(position)
        with self._database() as db:
            rows=db.execute('SELECT c.*, '
                '(SELECT COUNT(*) FROM builds b WHERE b.cycle_id=c.id AND b.round_number=c.current_round) AS build_count, '
                '(SELECT COUNT(*) FROM runs r WHERE r.cycle_id=c.id AND r.round_number=c.current_round) AS run_count '
                'FROM coverage_cycles c '+('WHERE '+' AND '.join(where) if where else '')+
                ' ORDER BY c.updated_at DESC,c.id DESC LIMIT ?',(*args,limit+1)).fetchall()
        return [dict(row) for row in rows]

    def mcp_build_runs(self, cycle_id, build_id, position, limit):
        """Reads a bounded union including pending unknown-Build Runs in deterministic order."""
        args=[cycle_id]; condition='b.cycle_id=?'
        run_args=[cycle_id]; run_condition='r.cycle_id=?'
        if build_id:
            condition+=' AND b.id=?'; args.append(build_id)
            run_condition+=' AND r.build_id=?'; run_args.append(build_id)
        query='''SELECT 'build' AS kind,b.id,b.id AS build_id,b.git_sha,b.target_sha_at_build,b.merge_base_sha,
            b.platform,b.coverage_engine,b.artifact_state AS state,b.created_at AS received_at,
            NULL AS analyzable,0 AS has_error,
            (SELECT COUNT(*) FROM runs r WHERE r.build_id=b.id AND r.cycle_id=b.cycle_id
              AND r.analyzable=1 AND r.state='uploaded' AND COALESCE(r.error_message,'')='') AS eligible_run_count
            FROM builds b WHERE '''+condition+''' UNION ALL
            SELECT 'run',r.id,r.build_id,b.git_sha,b.target_sha_at_build,b.merge_base_sha,
            COALESCE(b.platform,p.platform),COALESCE(b.coverage_engine,p.coverage_engine),r.state,r.received_at,
            r.analyzable,COALESCE(r.error_message,'')<>'',NULL FROM runs r
            LEFT JOIN builds b ON b.id=r.build_id AND b.cycle_id=r.cycle_id
            JOIN coverage_cycles c ON c.id=r.cycle_id
            LEFT JOIN project_platforms p ON p.project=c.project WHERE '''+run_condition
        tail=''
        if position:
            tail=' WHERE (received_at,kind,id)>(?,?,?)'
        with self._database() as db:
            rows=db.execute('SELECT * FROM ('+query+')'+tail+' ORDER BY received_at,kind,id LIMIT ?',
                            (*args,*run_args,*(position or []),limit+1)).fetchall()
        return [dict(row) for row in rows]

    def mcp_matching_build(self, cycle_id, head_sha):
        """Checks ready package identity against the live MR head without advancing Cycle head."""
        with self._database() as db:
            row=db.execute("SELECT id FROM builds WHERE cycle_id=? AND git_sha=? AND round_number=(SELECT current_round FROM coverage_cycles WHERE id=builds.cycle_id) AND artifact_state='ready' "
                           'ORDER BY created_at DESC,id DESC LIMIT 1',(cycle_id,head_sha)).fetchone()
        return row['id'] if row else None
