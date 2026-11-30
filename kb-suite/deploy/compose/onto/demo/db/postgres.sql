-- Demo operations database for kb-suite onto-data: a synthetic heat-exchange-station scenario.
-- Every name and number here is made up. 12 tables, 186 columns.
--
-- Load with psql as a superuser (the postgres image runs files in /docker-entrypoint-initdb.d):
--   DEMO_DB_READER_PASSWORD=<generated> psql -v ON_ERROR_STOP=1 -f postgres.sql
-- It creates the read-only login role "reader" for onto-data; the password comes from the environment.
--
-- What the data reproduces:
-- * station S03 has three pumps P-07, P-08, P-09 (P-08 is stopped);
-- * joining makeup_flow by station number gives each pump three rows per hour, by pump number one row;
-- * on 2026-11-29 the hourly makeup flow of S03 (all its pumps) averages 18.6 m³/h, the circulating
--   flow of its primary network averages 1330 m³/h (loss rate 1.40 %).

\getenv reader_password DEMO_DB_READER_PASSWORD

BEGIN;

-- ---------------------------------------------------------------- tables the ontology maps to
CREATE TABLE station_info (
  station_no varchar(8) PRIMARY KEY,
  name varchar(40) NOT NULL,
  district varchar(20) NOT NULL,
  address varchar(80),
  heat_area numeric(8, 2),
  unit_count integer,
  commission_year integer,
  control_mode varchar(20),
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE station_info IS '换热站表';
COMMENT ON COLUMN station_info.station_no IS '站号';
COMMENT ON COLUMN station_info.name IS '站名';
COMMENT ON COLUMN station_info.district IS '片区';
COMMENT ON COLUMN station_info.address IS '地址';
COMMENT ON COLUMN station_info.heat_area IS '供热面积 (万m²)';
COMMENT ON COLUMN station_info.unit_count IS '机组数';
COMMENT ON COLUMN station_info.commission_year IS '投运年份';
COMMENT ON COLUMN station_info.control_mode IS '控制方式';
COMMENT ON COLUMN station_info.remark IS '备注';

CREATE TABLE pump_spec (
  pump_id varchar(8) PRIMARY KEY,
  station_no varchar(8) NOT NULL,
  model varchar(20) NOT NULL,
  maker varchar(40),
  rated_flow numeric(6, 1) NOT NULL,
  max_flow numeric(6, 1) NOT NULL,
  rated_head numeric(6, 1),
  rated_power numeric(6, 1),
  install_date date,
  asset_state varchar(10),
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE pump_spec IS '补水泵规格表';
COMMENT ON COLUMN pump_spec.pump_id IS '泵编号';
COMMENT ON COLUMN pump_spec.station_no IS '站号';
COMMENT ON COLUMN pump_spec.model IS '型号';
COMMENT ON COLUMN pump_spec.maker IS '生产厂家';
COMMENT ON COLUMN pump_spec.rated_flow IS '额定流量 (m³/h)';
COMMENT ON COLUMN pump_spec.max_flow IS '最大流量 (m³/h)';
COMMENT ON COLUMN pump_spec.rated_head IS '额定扬程 (m)';
COMMENT ON COLUMN pump_spec.rated_power IS '额定功率 (kW)';
COMMENT ON COLUMN pump_spec.install_date IS '投运日期';
COMMENT ON COLUMN pump_spec.asset_state IS '台账状态';
COMMENT ON COLUMN pump_spec.remark IS '备注';

CREATE TABLE pump_status (
  id bigserial PRIMARY KEY,
  pump_id varchar(8) NOT NULL,
  ts timestamp NOT NULL,
  state varchar(10) NOT NULL,
  freq_hz numeric(5, 1) NOT NULL,
  current_a numeric(6, 1),
  outlet_mpa numeric(5, 3),
  run_hours numeric(8, 1),
  alarm_code varchar(10),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE pump_status IS '补水泵运行状态表';
COMMENT ON COLUMN pump_status.id IS '记录号';
COMMENT ON COLUMN pump_status.pump_id IS '泵编号';
COMMENT ON COLUMN pump_status.ts IS '时间';
COMMENT ON COLUMN pump_status.state IS '运行状态';
COMMENT ON COLUMN pump_status.freq_hz IS '运行频率 (Hz)';
COMMENT ON COLUMN pump_status.current_a IS '电流 (A)';
COMMENT ON COLUMN pump_status.outlet_mpa IS '出口压力 (MPa)';
COMMENT ON COLUMN pump_status.run_hours IS '累计运行时长 (h)';
COMMENT ON COLUMN pump_status.alarm_code IS '报警码';

CREATE TABLE makeup_flow (
  id bigserial PRIMARY KEY,
  station_no varchar(8) NOT NULL,
  pump_no varchar(8) NOT NULL,
  net_id varchar(8) NOT NULL,
  ts timestamp NOT NULL,
  hourly_m3 numeric(6, 1) NOT NULL,
  total_m3 numeric(10, 1),
  water_temp numeric(5, 1),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE makeup_flow IS '补水泵补水量表';
COMMENT ON COLUMN makeup_flow.id IS '记录号';
COMMENT ON COLUMN makeup_flow.station_no IS '站号';
COMMENT ON COLUMN makeup_flow.pump_no IS '泵编号';
COMMENT ON COLUMN makeup_flow.net_id IS '一次网编号';
COMMENT ON COLUMN makeup_flow.ts IS '时间';
COMMENT ON COLUMN makeup_flow.hourly_m3 IS '小时补水量 (m³/h)';
COMMENT ON COLUMN makeup_flow.total_m3 IS '累计补水量 (m³)';
COMMENT ON COLUMN makeup_flow.water_temp IS '补水温度 (℃)';

CREATE TABLE net_flow (
  id bigserial PRIMARY KEY,
  net_id varchar(8) NOT NULL,
  station_no varchar(8) NOT NULL,
  ts timestamp NOT NULL,
  circ_m3h numeric(8, 1) NOT NULL,
  supply_temp numeric(5, 1) NOT NULL,
  return_temp numeric(5, 1) NOT NULL,
  supply_mpa numeric(5, 3),
  return_mpa numeric(5, 3),
  heat_gj numeric(8, 2),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE net_flow IS '一次网流量表';
COMMENT ON COLUMN net_flow.id IS '记录号';
COMMENT ON COLUMN net_flow.net_id IS '一次网编号';
COMMENT ON COLUMN net_flow.station_no IS '站号';
COMMENT ON COLUMN net_flow.ts IS '时间';
COMMENT ON COLUMN net_flow.circ_m3h IS '循环水量 (m³/h)';
COMMENT ON COLUMN net_flow.supply_temp IS '供水温度 (℃)';
COMMENT ON COLUMN net_flow.return_temp IS '回水温度 (℃)';
COMMENT ON COLUMN net_flow.supply_mpa IS '供水压力 (MPa)';
COMMENT ON COLUMN net_flow.return_mpa IS '回水压力 (MPa)';
COMMENT ON COLUMN net_flow.heat_gj IS '小时供热量 (GJ)';

CREATE TABLE tank_spec (
  tank_id varchar(8) PRIMARY KEY,
  station_no varchar(8) NOT NULL,
  pump_id varchar(8) NOT NULL,
  volume_m3 numeric(6, 1) NOT NULL,
  level_pct numeric(5, 1) NOT NULL,
  material varchar(20),
  low_alarm_pct numeric(5, 1),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE tank_spec IS '补水箱表';
COMMENT ON COLUMN tank_spec.tank_id IS '水箱编号';
COMMENT ON COLUMN tank_spec.station_no IS '站号';
COMMENT ON COLUMN tank_spec.pump_id IS '泵编号';
COMMENT ON COLUMN tank_spec.volume_m3 IS '容积 (m³)';
COMMENT ON COLUMN tank_spec.level_pct IS '液位 (%)';
COMMENT ON COLUMN tank_spec.material IS '材质';
COMMENT ON COLUMN tank_spec.low_alarm_pct IS '低位报警值 (%)';

CREATE TABLE pressure_point (
  point_id varchar(8) PRIMARY KEY,
  net_id varchar(8) NOT NULL,
  station_no varchar(8) NOT NULL,
  set_mpa numeric(5, 3) NOT NULL,
  now_mpa numeric(5, 3) NOT NULL,
  read_at timestamp NOT NULL,
  deadband_mpa numeric(5, 3),
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE pressure_point IS '定压点表';
COMMENT ON COLUMN pressure_point.point_id IS '定压点编号';
COMMENT ON COLUMN pressure_point.net_id IS '一次网编号';
COMMENT ON COLUMN pressure_point.station_no IS '站号';
COMMENT ON COLUMN pressure_point.set_mpa IS '设定压力 (MPa)';
COMMENT ON COLUMN pressure_point.now_mpa IS '实测压力 (MPa)';
COMMENT ON COLUMN pressure_point.read_at IS '读数时间';
COMMENT ON COLUMN pressure_point.deadband_mpa IS '压力死区 (MPa)';
COMMENT ON COLUMN pressure_point.remark IS '备注';

CREATE TABLE dispatch_center (
  center_id varchar(8) PRIMARY KEY,
  name varchar(40) NOT NULL,
  district varchar(20),
  level varchar(10),
  shift_group varchar(20),
  opened_year integer,
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE dispatch_center IS '调度中心表';
COMMENT ON COLUMN dispatch_center.center_id IS '调度中心编号';
COMMENT ON COLUMN dispatch_center.name IS '名称';
COMMENT ON COLUMN dispatch_center.district IS '片区';
COMMENT ON COLUMN dispatch_center.level IS '调度级别';
COMMENT ON COLUMN dispatch_center.shift_group IS '值班组';
COMMENT ON COLUMN dispatch_center.opened_year IS '启用年份';
COMMENT ON COLUMN dispatch_center.remark IS '备注';

-- ---------------------------------------------------------------- tables nothing maps to
CREATE TABLE inspection_record (
  id bigserial PRIMARY KEY,
  station_no varchar(8) NOT NULL,
  inspected_at timestamp NOT NULL,
  crew varchar(20),
  route varchar(40),
  item_count integer,
  abnormal_count integer,
  result varchar(20),
  photo_count integer,
  duration_min integer,
  weather varchar(10),
  temp_c numeric(5, 1),
  gps_ok boolean,
  signed boolean,
  score integer,
  reviewer_group varchar(20),
  reviewed_at timestamp,
  plan_no varchar(12),
  device_count integer,
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE inspection_record IS '巡检记录表';
COMMENT ON COLUMN inspection_record.id IS '记录号';
COMMENT ON COLUMN inspection_record.station_no IS '站号';
COMMENT ON COLUMN inspection_record.inspected_at IS '巡检时间';
COMMENT ON COLUMN inspection_record.crew IS '巡检班组';
COMMENT ON COLUMN inspection_record.route IS '巡检路线';
COMMENT ON COLUMN inspection_record.item_count IS '巡检项数';
COMMENT ON COLUMN inspection_record.abnormal_count IS '异常项数';
COMMENT ON COLUMN inspection_record.result IS '巡检结论';
COMMENT ON COLUMN inspection_record.photo_count IS '照片数';
COMMENT ON COLUMN inspection_record.duration_min IS '用时 (min)';
COMMENT ON COLUMN inspection_record.weather IS '天气';
COMMENT ON COLUMN inspection_record.temp_c IS '巡检时气温 (℃)';
COMMENT ON COLUMN inspection_record.gps_ok IS '定位有效';
COMMENT ON COLUMN inspection_record.signed IS '是否签字';
COMMENT ON COLUMN inspection_record.score IS '评分';
COMMENT ON COLUMN inspection_record.reviewer_group IS '复核班组';
COMMENT ON COLUMN inspection_record.reviewed_at IS '复核时间';
COMMENT ON COLUMN inspection_record.plan_no IS '计划编号';
COMMENT ON COLUMN inspection_record.device_count IS '设备数';
COMMENT ON COLUMN inspection_record.remark IS '备注';

CREATE TABLE maintenance_order (
  order_no varchar(12) PRIMARY KEY,
  station_no varchar(8) NOT NULL,
  device_no varchar(12),
  fault_type varchar(20),
  fault_desc varchar(200),
  urgency varchar(10),
  opened_at timestamp,
  accepted_at timestamp,
  finished_at timestamp,
  crew varchar(20),
  labor_hours numeric(6, 1),
  material_cost numeric(10, 2),
  labor_cost numeric(10, 2),
  total_cost numeric(10, 2),
  order_state varchar(10),
  rating integer,
  rework boolean,
  source varchar(10),
  approver_group varchar(20),
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE maintenance_order IS '维修工单表';
COMMENT ON COLUMN maintenance_order.order_no IS '工单号';
COMMENT ON COLUMN maintenance_order.station_no IS '站号';
COMMENT ON COLUMN maintenance_order.device_no IS '设备编号';
COMMENT ON COLUMN maintenance_order.fault_type IS '故障类型';
COMMENT ON COLUMN maintenance_order.fault_desc IS '故障描述';
COMMENT ON COLUMN maintenance_order.urgency IS '紧急程度';
COMMENT ON COLUMN maintenance_order.opened_at IS '报修时间';
COMMENT ON COLUMN maintenance_order.accepted_at IS '接单时间';
COMMENT ON COLUMN maintenance_order.finished_at IS '完工时间';
COMMENT ON COLUMN maintenance_order.crew IS '维修班组';
COMMENT ON COLUMN maintenance_order.labor_hours IS '工时 (h)';
COMMENT ON COLUMN maintenance_order.material_cost IS '材料费 (元)';
COMMENT ON COLUMN maintenance_order.labor_cost IS '人工费 (元)';
COMMENT ON COLUMN maintenance_order.total_cost IS '合计 (元)';
COMMENT ON COLUMN maintenance_order.order_state IS '工单状态';
COMMENT ON COLUMN maintenance_order.rating IS '满意度';
COMMENT ON COLUMN maintenance_order.rework IS '是否返修';
COMMENT ON COLUMN maintenance_order.source IS '报修来源';
COMMENT ON COLUMN maintenance_order.approver_group IS '审批组';
COMMENT ON COLUMN maintenance_order.remark IS '备注';

CREATE TABLE spare_part (
  part_no varchar(12) PRIMARY KEY,
  part_name varchar(40) NOT NULL,
  spec varchar(40),
  category varchar(20),
  unit varchar(8),
  qty integer,
  safety_qty integer,
  unit_price numeric(10, 2),
  warehouse varchar(20),
  shelf varchar(10),
  supplier varchar(40),
  lead_days integer,
  last_in_at timestamp,
  last_out_at timestamp,
  in_qty_ytd integer,
  out_qty_ytd integer,
  batch_no varchar(12),
  expire_date date,
  is_critical boolean,
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE spare_part IS '备件库存表';
COMMENT ON COLUMN spare_part.part_no IS '备件编号';
COMMENT ON COLUMN spare_part.part_name IS '备件名称';
COMMENT ON COLUMN spare_part.spec IS '规格';
COMMENT ON COLUMN spare_part.category IS '类别';
COMMENT ON COLUMN spare_part.unit IS '计量单位';
COMMENT ON COLUMN spare_part.qty IS '库存数量';
COMMENT ON COLUMN spare_part.safety_qty IS '安全库存';
COMMENT ON COLUMN spare_part.unit_price IS '单价 (元)';
COMMENT ON COLUMN spare_part.warehouse IS '仓库';
COMMENT ON COLUMN spare_part.shelf IS '货架';
COMMENT ON COLUMN spare_part.supplier IS '供应商';
COMMENT ON COLUMN spare_part.lead_days IS '采购周期 (天)';
COMMENT ON COLUMN spare_part.last_in_at IS '最近入库时间';
COMMENT ON COLUMN spare_part.last_out_at IS '最近出库时间';
COMMENT ON COLUMN spare_part.in_qty_ytd IS '本年入库量';
COMMENT ON COLUMN spare_part.out_qty_ytd IS '本年出库量';
COMMENT ON COLUMN spare_part.batch_no IS '批次号';
COMMENT ON COLUMN spare_part.expire_date IS '有效期';
COMMENT ON COLUMN spare_part.is_critical IS '关键备件';
COMMENT ON COLUMN spare_part.remark IS '备注';

CREATE TABLE weather_hourly (
  id bigserial PRIMARY KEY,
  district varchar(20) NOT NULL,
  ts timestamp NOT NULL,
  outdoor_temp numeric(5, 1),
  feels_like numeric(5, 1),
  humidity numeric(5, 1),
  wind_speed numeric(5, 1),
  wind_dir varchar(4),
  pressure_hpa numeric(6, 1),
  rain_mm numeric(5, 1),
  snow_cm numeric(5, 1),
  cloud_pct numeric(5, 1),
  visibility_km numeric(5, 1),
  solar_wm2 numeric(6, 1),
  dew_point numeric(5, 1),
  phenomenon varchar(10),
  aqi integer,
  uv integer,
  feed_no varchar(8),
  station_code varchar(8),
  remark varchar(200),
  created_at timestamp NOT NULL DEFAULT '2026-01-01 00:00:00',
  updated_at timestamp NOT NULL DEFAULT '2026-11-01 00:00:00',
  is_deleted boolean NOT NULL DEFAULT false
);
COMMENT ON TABLE weather_hourly IS '室外气象表';
COMMENT ON COLUMN weather_hourly.id IS '记录号';
COMMENT ON COLUMN weather_hourly.district IS '片区';
COMMENT ON COLUMN weather_hourly.ts IS '时间';
COMMENT ON COLUMN weather_hourly.outdoor_temp IS '室外气温 (℃)';
COMMENT ON COLUMN weather_hourly.feels_like IS '体感气温 (℃)';
COMMENT ON COLUMN weather_hourly.humidity IS '相对湿度 (%)';
COMMENT ON COLUMN weather_hourly.wind_speed IS '风速 (m/s)';
COMMENT ON COLUMN weather_hourly.wind_dir IS '风向';
COMMENT ON COLUMN weather_hourly.pressure_hpa IS '气压 (hPa)';
COMMENT ON COLUMN weather_hourly.rain_mm IS '降水量 (mm)';
COMMENT ON COLUMN weather_hourly.snow_cm IS '积雪 (cm)';
COMMENT ON COLUMN weather_hourly.cloud_pct IS '云量 (%)';
COMMENT ON COLUMN weather_hourly.visibility_km IS '能见度 (km)';
COMMENT ON COLUMN weather_hourly.solar_wm2 IS '辐射 (W/m²)';
COMMENT ON COLUMN weather_hourly.dew_point IS '露点 (℃)';
COMMENT ON COLUMN weather_hourly.phenomenon IS '天气现象';
COMMENT ON COLUMN weather_hourly.aqi IS '空气质量指数';
COMMENT ON COLUMN weather_hourly.uv IS '紫外线指数';
COMMENT ON COLUMN weather_hourly.feed_no IS '数据源编号';
COMMENT ON COLUMN weather_hourly.station_code IS '气象站代码';
COMMENT ON COLUMN weather_hourly.remark IS '备注';

-- ---------------------------------------------------------------- data
INSERT INTO station_info (station_no, name, district, address, heat_area, unit_count, commission_year, control_mode)
VALUES ('S01', '1 号站', '东区', '示例路 1 号', 12.40, 2, 2016, '自动'),
       ('S02', '2 号站', '东区', '示例路 2 号', 10.80, 2, 2017, '自动'),
       ('S03', '3 号站', '西区', '示例路 3 号', 15.60, 3, 2015, '自动'),
       ('S04', '4 号站', '西区', '示例路 4 号', 9.20, 2, 2019, '手动'),
       ('S05', '5 号站', '南区', '示例路 5 号', 11.10, 2, 2018, '自动'),
       ('S06', '6 号站', '北区', '示例路 6 号', 8.70, 1, 2020, '自动');

-- S03's pumps first, so the first rows of pump_spec are P-07 … P-11
INSERT INTO pump_spec (pump_id, station_no, model, maker, rated_flow, max_flow, rated_head, rated_power,
                       install_date, asset_state)
VALUES ('P-07', 'S03', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2015-10-01', '在用'),
       ('P-08', 'S03', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2015-10-01', '在用'),
       ('P-09', 'S03', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2018-09-15', '在用'),
       ('P-10', 'S04', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2019-09-20', '在用'),
       ('P-11', 'S04', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2019-09-20', '在用'),
       ('P-12', 'S04', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2019-09-20', '备用'),
       ('P-01', 'S01', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2016-10-01', '在用'),
       ('P-02', 'S01', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2016-10-01', '在用'),
       ('P-03', 'S01', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2016-10-01', '备用'),
       ('P-04', 'S02', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2017-10-01', '在用'),
       ('P-05', 'S02', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2017-10-01', '在用'),
       ('P-06', 'S02', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2017-10-01', '备用'),
       ('P-13', 'S05', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2018-10-01', '在用'),
       ('P-14', 'S05', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2018-10-01', '在用'),
       ('P-15', 'S05', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2018-10-01', '备用'),
       ('P-16', 'S06', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2020-10-01', '在用'),
       ('P-17', 'S06', 'BZ-80', '示例泵业', 45.0, 52.0, 32.0, 7.5, '2020-10-01', '在用'),
       ('P-18', 'S06', 'BZ-100', '示例泵业', 60.0, 70.0, 36.0, 11.0, '2020-10-01', '备用');

-- hourly status 2026-11-27 00:00 … 2026-11-29 23:00; P-08 and the spare pumps are stopped
INSERT INTO pump_status (pump_id, ts, state, freq_hz, current_a, outlet_mpa, run_hours, alarm_code)
SELECT p.pump_id, h.ts,
       CASE WHEN p.pump_id = 'P-08' OR p.asset_state = '备用' THEN '停止' ELSE '运行' END,
       CASE WHEN p.pump_id = 'P-08' OR p.asset_state = '备用' THEN 0.0
            ELSE round((44 + 3 * sin(extract(hour FROM h.ts) / 24.0 * 2 * pi()))::numeric, 1) END,
       CASE WHEN p.pump_id = 'P-08' OR p.asset_state = '备用' THEN 0.0 ELSE 12.5 END,
       0.420, 8000 + extract(epoch FROM h.ts - timestamp '2026-11-27') / 3600, NULL
FROM pump_spec p
CROSS JOIN generate_series(timestamp '2026-11-27 00:00', timestamp '2026-11-29 23:00', interval '1 hour') AS h(ts);

-- hourly makeup flow per pump; S03 on 2026-11-29 is written out below
INSERT INTO makeup_flow (station_no, pump_no, net_id, ts, hourly_m3, total_m3, water_temp)
SELECT p.station_no, p.pump_id, CASE WHEN p.station_no IN ('S01', 'S02', 'S03') THEN 'N1' ELSE 'N2' END, h.ts,
       CASE WHEN p.pump_id = 'P-08' OR p.asset_state = '备用' THEN 0.0
            ELSE round((8 + 3 * cos((extract(hour FROM h.ts) - 3) / 24.0 * 2 * pi()))::numeric, 1) END,
       NULL, 12.0
FROM pump_spec p
CROSS JOIN generate_series(timestamp '2026-11-27 00:00', timestamp '2026-11-29 23:00', interval '1 hour') AS h(ts)
WHERE NOT (p.station_no = 'S03' AND h.ts >= timestamp '2026-11-29 00:00');

INSERT INTO makeup_flow (station_no, pump_no, net_id, ts, hourly_m3, total_m3, water_temp)
SELECT 'S03', v.pump_no, 'N1', timestamp '2026-11-29 00:00' + (v.h * interval '1 hour'), v.m3, NULL::numeric, 12.0
FROM (VALUES
  ('P-07', 0, 11.8), ('P-07', 1, 12.5), ('P-07', 2, 12.8), ('P-07', 3, 13.0), ('P-07', 4, 12.8), ('P-07', 5, 12.5),
  ('P-07', 6, 11.8), ('P-07', 7, 11.2), ('P-07', 8, 10.2), ('P-07', 9, 9.4), ('P-07', 10, 6.2), ('P-07', 11, 7.5),
  ('P-07', 12, 6.9), ('P-07', 13, 6.2), ('P-07', 14, 5.9), ('P-07', 15, 5.7), ('P-07', 16, 5.9), ('P-07', 17, 6.2),
  ('P-07', 18, 6.9), ('P-07', 19, 7.6), ('P-07', 20, 8.5), ('P-07', 21, 9.4), ('P-07', 22, 10.3), ('P-07', 23, 11.2),
  ('P-09', 0, 11.2), ('P-09', 1, 11.8), ('P-09', 2, 12.4), ('P-09', 3, 12.7), ('P-09', 4, 12.9), ('P-09', 5, 12.7),
  ('P-09', 6, 12.4), ('P-09', 7, 11.8), ('P-09', 8, 11.2), ('P-09', 9, 10.3), ('P-09', 10, 6.4), ('P-09', 11, 8.6),
  ('P-09', 12, 7.7), ('P-09', 13, 7.1), ('P-09', 14, 6.5), ('P-09', 15, 6.2), ('P-09', 16, 6.0), ('P-09', 17, 6.2),
  ('P-09', 18, 6.5), ('P-09', 19, 7.1), ('P-09', 20, 7.8), ('P-09', 21, 8.6), ('P-09', 22, 9.5), ('P-09', 23, 10.4)
) AS v(pump_no, h, m3)
UNION ALL
SELECT 'S03', 'P-08', 'N1', h.ts, 0.0, NULL::numeric, 12.0
FROM generate_series(timestamp '2026-11-29 00:00', timestamp '2026-11-29 23:00', interval '1 hour') AS h(ts);

UPDATE makeup_flow m SET total_m3 = s.total
FROM (SELECT id, sum(hourly_m3) OVER (PARTITION BY pump_no ORDER BY ts) + 1000 AS total FROM makeup_flow) s
WHERE m.id = s.id;

-- hourly primary-network flow per station; S03 on 2026-11-29 is written out below
INSERT INTO net_flow (net_id, station_no, ts, circ_m3h, supply_temp, return_temp, supply_mpa, return_mpa, heat_gj)
SELECT CASE WHEN s.station_no IN ('S01', 'S02', 'S03') THEN 'N1' ELSE 'N2' END, s.station_no, h.ts,
       round((1200 + 40 * cos((extract(hour FROM h.ts) - 6) / 24.0 * 2 * pi()))::numeric, 1),
       85.0, 52.0, 0.820, 0.310, 4.10
FROM station_info s
CROSS JOIN generate_series(timestamp '2026-11-27 00:00', timestamp '2026-11-29 23:00', interval '1 hour') AS h(ts)
WHERE NOT (s.station_no = 'S03' AND h.ts >= timestamp '2026-11-29 00:00');

INSERT INTO net_flow (net_id, station_no, ts, circ_m3h, supply_temp, return_temp, supply_mpa, return_mpa, heat_gj)
SELECT 'N1', 'S03', timestamp '2026-11-29 00:00' + (v.h * interval '1 hour'), v.circ, 86.0, 53.0, 0.830, 0.320, 4.60
FROM (VALUES (0, 1330), (1, 1340), (2, 1349), (3, 1357), (4, 1363), (5, 1367), (6, 1368), (7, 1367), (8, 1363),
             (9, 1357), (10, 1349), (11, 1340), (12, 1330), (13, 1320), (14, 1311), (15, 1303), (16, 1297),
             (17, 1293), (18, 1292), (19, 1293), (20, 1297), (21, 1303), (22, 1311), (23, 1320)) AS v(h, circ);

INSERT INTO tank_spec (tank_id, station_no, pump_id, volume_m3, level_pct, material, low_alarm_pct)
VALUES ('T-01', 'S01', 'P-01', 20.0, 78.0, '不锈钢', 30.0),
       ('T-02', 'S02', 'P-04', 20.0, 81.5, '不锈钢', 30.0),
       ('T-03', 'S03', 'P-07', 30.0, 64.0, '不锈钢', 30.0),
       ('T-04', 'S04', 'P-10', 20.0, 72.5, '不锈钢', 30.0),
       ('T-05', 'S05', 'P-13', 20.0, 69.0, '玻璃钢', 30.0),
       ('T-06', 'S06', 'P-16', 15.0, 88.0, '玻璃钢', 30.0);

INSERT INTO pressure_point (point_id, net_id, station_no, set_mpa, now_mpa, read_at, deadband_mpa)
VALUES ('DY-01', 'N1', 'S03', 0.300, 0.288, '2026-11-29 23:00:00', 0.010),
       ('DY-02', 'N2', 'S05', 0.300, 0.302, '2026-11-29 23:00:00', 0.010);

INSERT INTO dispatch_center (center_id, name, district, level, shift_group, opened_year)
VALUES ('DC-01', '东区调度中心', '东区', '片区级', '甲班', 2015),
       ('DC-02', '西区调度中心', '西区', '片区级', '乙班', 2016);

INSERT INTO inspection_record (station_no, inspected_at, crew, route, item_count, abnormal_count, result, photo_count,
                               duration_min, weather, temp_c, gps_ok, signed, score, reviewer_group, reviewed_at,
                               plan_no, device_count)
VALUES ('S03', '2026-11-29 09:00', '巡检一组', '西区线', 24, 1, '基本正常', 6, 45, '晴', -3.0, true, true, 92,
        '复核组', '2026-11-29 15:00', 'XJ-1129-01', 12),
       ('S01', '2026-11-29 10:30', '巡检二组', '东区线', 20, 0, '正常', 4, 38, '晴', -2.0, true, true, 96,
        '复核组', '2026-11-29 16:00', 'XJ-1129-02', 10);

INSERT INTO maintenance_order (order_no, station_no, device_no, fault_type, fault_desc, urgency, opened_at,
                               accepted_at, finished_at, crew, labor_hours, material_cost, labor_cost, total_cost,
                               order_state, rating, rework, source, approver_group)
VALUES ('WX-2611-001', 'S03', 'EQ-0308', '机械', '轴承异响', '一般', '2026-11-28 08:10', '2026-11-28 08:40',
        '2026-11-28 12:00', '维修一组', 3.5, 420.00, 350.00, 770.00, '已完工', 5, false, '巡检', '审批组'),
       ('WX-2611-002', 'S05', 'EQ-0512', '电气', '变频器报警', '紧急', '2026-11-29 02:30', '2026-11-29 02:50',
        NULL, '维修二组', 1.0, 0.00, 100.00, 100.00, '处理中', NULL, false, '监控', '审批组');

INSERT INTO spare_part (part_no, part_name, spec, category, unit, qty, safety_qty, unit_price, warehouse, shelf,
                        supplier, lead_days, last_in_at, last_out_at, in_qty_ytd, out_qty_ytd, batch_no,
                        expire_date, is_critical)
VALUES ('BJ-001', '机械密封', 'BZ-80 用', '泵配件', '套', 12, 4, 380.00, '中心库', 'A-03', '示例供应商', 15,
        '2026-10-20 10:00', '2026-11-28 09:00', 30, 18, 'PC-2610', NULL, true),
       ('BJ-002', '轴承', '6308', '泵配件', '个', 40, 10, 65.00, '中心库', 'A-05', '示例供应商', 7,
        '2026-09-12 14:00', '2026-11-28 09:00', 60, 20, 'PC-2609', NULL, false);

INSERT INTO weather_hourly (district, ts, outdoor_temp, feels_like, humidity, wind_speed, wind_dir, pressure_hpa,
                            rain_mm, snow_cm, cloud_pct, visibility_km, solar_wm2, dew_point, phenomenon, aqi, uv,
                            feed_no, station_code)
SELECT d.district, h.ts, round((-4 + 4 * sin((extract(hour FROM h.ts) - 9) / 24.0 * 2 * pi()))::numeric, 1),
       round((-7 + 4 * sin((extract(hour FROM h.ts) - 9) / 24.0 * 2 * pi()))::numeric, 1),
       55.0, 2.5, '西北', 1021.0, 0.0, 0.0, 20.0, 15.0, 120.0, -12.0, '晴', 60, 1, 'WF-01', 'QX-01'
FROM (VALUES ('东区'), ('西区'), ('南区'), ('北区')) AS d(district)
CROSS JOIN generate_series(timestamp '2026-11-29 00:00', timestamp '2026-11-29 23:00', interval '1 hour') AS h(ts);

ANALYZE;

-- ---------------------------------------------------------------- the read-only account onto-data uses
CREATE ROLE reader LOGIN PASSWORD :'reader_password';
GRANT CONNECT ON DATABASE :"DBNAME" TO reader;
GRANT USAGE ON SCHEMA public TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO reader;

COMMIT;
