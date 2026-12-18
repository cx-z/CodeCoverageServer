"""Build actual pre-round schemas for older migration regressions."""


def remove_round_schema(connection):
    connection.commit()
    connection.execute('PRAGMA foreign_keys=OFF')
    for table in ('cycle_analysis_states','mr_mark_state'):
        row=connection.execute("SELECT sql FROM sqlite_master WHERE name=?",(table,)).fetchone()
        if row is None:
            continue
        sql=row[0].replace('"'+table+'"',table).replace('CREATE TABLE '+table,'CREATE TABLE '+table+'_legacy',1)
        sql=sql.replace('REFERENCES cycle_rounds(task_id)','REFERENCES coverage_cycles(id)')
        connection.execute(sql)
        connection.execute('INSERT INTO '+table+'_legacy SELECT * FROM '+table)
        connection.execute('DROP TABLE '+table)
        connection.execute('ALTER TABLE '+table+'_legacy RENAME TO '+table)
    connection.execute('DROP TRIGGER coverage_cycle_round_insert')
    connection.execute('DROP TRIGGER builds_round_immutable')
    connection.execute('DROP TRIGGER runs_round_immutable')
    for index in ('builds_round','runs_round'):
        connection.execute('DROP INDEX '+index)
    for table,column in (('coverage_cycles','current_round'),('builds','round_number'),('runs','round_number')):
        connection.execute('ALTER TABLE '+table+' DROP COLUMN '+column)
    for table in ('round_build_exceptions','retirement_records','cycle_rounds'):
        connection.execute('DROP TABLE '+table)
    connection.execute('PRAGMA user_version=8')
    connection.commit()
