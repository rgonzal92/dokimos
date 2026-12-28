CREATE UNIQUE INDEX temp.v1_meta_key ON v1_meta(key);

INSERT INTO repos SELECT * FROM temp.v1_repos;

INSERT INTO indexed_files(repo_id,rel_path,blake3_hash,lang,last_synced_ms)
SELECT repo_id,rel_path,blake3_hash,lang,last_synced_ms FROM temp.v1_indexed_files;

INSERT INTO code_nodes
SELECT node_id,file_id,kind,name,terms,line,attrs
FROM temp.v1_code_nodes JOIN indexed_files USING(repo_id,rel_path);

INSERT INTO code_edges SELECT * FROM temp.v1_code_edges;

INSERT INTO schema_constraints SELECT * FROM temp.v1_schema_constraints;

INSERT INTO pages(page_id,route_pattern,host_route,section_path,title,frame_chain,churn_30d,last_tested_ms,
    frame_from_source,page_objects)
SELECT page_id,route_pattern,host_route,section_path,title,frame_chain,churn_30d,last_tested_ms,
    EXISTS(SELECT 1 FROM temp.v1_meta WHERE key='source:frame:'||page_id AND value=frame_chain),
    (SELECT value FROM temp.v1_meta WHERE key='spec_objects:'||route_pattern AND json_valid(value))
FROM temp.v1_pages;

INSERT INTO page_nodes SELECT * FROM temp.v1_page_nodes;

INSERT OR IGNORE INTO pages(route_pattern) SELECT route_pattern FROM temp.v1_route_samples;

INSERT INTO route_samples
SELECT page_id,sample_path,source,updated_ms FROM temp.v1_route_samples JOIN pages USING(route_pattern);

INSERT INTO locator_cache(locator_id,from_source,intent,test_id,aria_role,aria_name,stable_selector)
SELECT rowid,
    EXISTS(SELECT 1 FROM temp.v1_meta WHERE key='source:locator:'||page_id||':'||intent),
    intent,test_id,aria_role,aria_name,stable_selector FROM temp.v1_locator_cache;

INSERT INTO page_locators
SELECT page_id,intent,rowid,frame_chain,
    EXISTS(SELECT 1 FROM temp.v1_meta WHERE key='source:locator:'||page_id||':'||intent),
    (SELECT h.value FROM temp.v1_meta AS m, json_each(m.value) AS h
     WHERE m.key='source:handlers:'||page_id AND h.key=intent AND h.type='text'),
    heal_count,hit_count,a11y_regressed,updated_ms,NULL
FROM temp.v1_locator_cache;

INSERT INTO unresolved_refs(repo_id,file_id,rel_path,line,target_symbol,reason)
SELECT w.value->>'repo',file_id,w.value->>'path',w.value->>'line',w.value->>'target',w.value->>'reason'
FROM temp.v1_meta AS m, json_each(m.value) AS w
JOIN repos ON repos.repo_id=w.value->>'repo'
LEFT JOIN indexed_files AS f ON f.repo_id=w.value->>'repo' AND f.rel_path=w.value->>'path'
WHERE m.key='warnings';

INSERT INTO meta SELECT key,value FROM temp.v1_meta
WHERE key NOT IN ('warnings','warning_count','extraction_revision')
AND key NOT GLOB 'source:*' AND key NOT GLOB 'spec_objects:*';
