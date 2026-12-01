// Demo pipe-network graph for kb-suite onto-data: synthetic data only.
// 4 node labels (HeatSource, Pipe, Valve, Station) and 3 relationship types (FEEDS, CONNECTS, SERVES).
// Load with: cypher-shell -u <admin> -p <password> -f neo4j.cypher
// Station S03 has 12 pipe segments around it (property station_no = 'S03').

CREATE CONSTRAINT pipe_id IF NOT EXISTS FOR (p:Pipe) REQUIRE p.pipe_id IS UNIQUE;
CREATE CONSTRAINT valve_id IF NOT EXISTS FOR (v:Valve) REQUIRE v.valve_id IS UNIQUE;
CREATE CONSTRAINT station_no IF NOT EXISTS FOR (s:Station) REQUIRE s.station_no IS UNIQUE;
CREATE CONSTRAINT source_id IF NOT EXISTS FOR (h:HeatSource) REQUIRE h.source_id IS UNIQUE;

MERGE (h:HeatSource {source_id: 'HS-01'}) SET h.name = '示例热源厂', h.capacity_mw = 280;

UNWIND [
  {no: 'S01', name: '1 号站'}, {no: 'S02', name: '2 号站'}, {no: 'S03', name: '3 号站'},
  {no: 'S04', name: '4 号站'}, {no: 'S05', name: '5 号站'}, {no: 'S06', name: '6 号站'}
] AS s
MERGE (st:Station {station_no: s.no}) SET st.name = s.name;

// pipes: 6 per station, S03 gets 12; each station's pipes form a chain
UNWIND ['S01', 'S02', 'S03', 'S04', 'S05', 'S06'] AS station
WITH station, CASE station WHEN 'S03' THEN 12 ELSE 6 END AS n
UNWIND range(1, n) AS i
MERGE (p:Pipe {pipe_id: station + '-G' + right('0' + toString(i), 2)})
SET p.station_no = station, p.dn_mm = CASE WHEN i <= 2 THEN 400 ELSE 250 END, p.length_m = 80 + i * 15,
    p.material = '钢';

UNWIND ['S01', 'S02', 'S03', 'S04', 'S05', 'S06'] AS station
MATCH (p:Pipe {station_no: station})
WITH station, p ORDER BY p.pipe_id
WITH station, collect(p) AS pipes
UNWIND range(0, size(pipes) - 2) AS i
WITH station, pipes[i] AS a, pipes[i + 1] AS b
MERGE (a)-[:CONNECTS {kind: '直连'}]->(b);

// one section valve between the 4th and 5th pipe of each station; the valve joins both pipes
UNWIND ['S01', 'S02', 'S03', 'S04', 'S05', 'S06'] AS station
MATCH (a:Pipe {pipe_id: station + '-G04'}), (b:Pipe {pipe_id: station + '-G05'})
MERGE (v:Valve {valve_id: station + '-F01'})
SET v.kind = '分段阀', v.state = '开', v.dn_mm = 250, v.station_no = station
MERGE (a)-[:CONNECTS {kind: '经阀门'}]->(v)
MERGE (v)-[:CONNECTS {kind: '经阀门'}]->(b);

// the heat source feeds each station's first pipe; each station's last pipe serves the station
UNWIND ['S01', 'S02', 'S03', 'S04', 'S05', 'S06'] AS station
MATCH (h:HeatSource {source_id: 'HS-01'}), (first:Pipe {pipe_id: station + '-G01'}), (st:Station {station_no: station})
MATCH (last:Pipe {station_no: station}) WHERE NOT (last)-[:CONNECTS]->()
MERGE (h)-[:FEEDS]->(first)
MERGE (last)-[:SERVES]->(st);
