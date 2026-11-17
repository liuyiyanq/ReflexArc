package reset

import (
	"context"
	"database/sql"
	"database/sql/driver"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"slices"
	"strconv"
	"time"

	"github.com/go-sql-driver/mysql"
	"github.com/pkg/errors"
	"github.com/redis/go-redis/v9"
)

// RedisSeedTable 是模板 schema 里存放 Redis fixture 的表.
const RedisSeedTable = "_redis_seed"

var identRe = regexp.MustCompile(`^[a-z0-9_]+$`)

// Instance 是一个环境实例的状态存储位置.
type Instance struct {
	// Schema 是实例独占的 MySQL 库名，如 env_17
	Schema string
	// RedisDB 是实例独占的 Redis db 编号
	RedisDB int
	// AppURL 是 envd 访问 App 的地址，如 http://127.0.0.1:18001
	AppURL string
	// ResetToken 是调用 App /__reset 要带的 X-Reset-Token
	ResetToken string
}

// Timings 记录一次重置各阶段的耗时.
type Timings struct {
	MySQL time.Duration
	Redis time.Duration
	App   time.Duration
	Total time.Duration
}

// Resetter 把实例状态恢复到模板 schema 对应的 fixture.
type Resetter struct {
	db       *sql.DB
	redis    *redis.Options
	template string
	tables   []string
	http     *http.Client
}

// New 读取模板 schema 的表清单；db 连到 MySQL 服务（不限定库）.
func New(ctx context.Context, db *sql.DB, redisOpts *redis.Options, template string) (*Resetter, error) {
	if db == nil || redisOpts == nil {
		return nil, errors.New("db or redis options is nil")
	}
	if !identRe.MatchString(template) {
		return nil, errors.Errorf("invalid template schema %q", template)
	}
	rows, err := db.QueryContext(ctx,
		"SELECT table_name FROM information_schema.tables WHERE table_schema = ? ORDER BY table_name", template)
	if err != nil {
		return nil, errors.Wrap(err, "list template tables")
	}
	defer rows.Close()
	var tables []string
	for rows.Next() {
		var t string
		if err := rows.Scan(&t); err != nil {
			return nil, errors.Wrap(err, "scan table name")
		}
		tables = append(tables, t)
	}
	if err := rows.Err(); err != nil {
		return nil, errors.Wrap(err, "list template tables")
	}
	if len(tables) == 0 {
		return nil, errors.Errorf("template schema %q has no tables", template)
	}
	return &Resetter{
		db:       db,
		redis:    redisOpts,
		template: template,
		tables:   tables,
		http:     &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{Proxy: nil}},
	}, nil
}

// Tables 返回模板 schema 的表名.
func (r *Resetter) Tables() []string {
	return r.tables
}

// Prepare 建立实例 schema，并按模板建好表结构；实例创建时调用一次.
func (r *Resetter) Prepare(ctx context.Context, inst Instance) error {
	if !identRe.MatchString(inst.Schema) {
		return errors.Errorf("invalid instance schema %q", inst.Schema)
	}
	stmts := []string{fmt.Sprintf("CREATE DATABASE IF NOT EXISTS `%s` CHARACTER SET utf8mb4", inst.Schema)}
	for _, t := range r.tables {
		stmts = append(stmts, fmt.Sprintf("CREATE TABLE IF NOT EXISTS `%s`.`%s` LIKE `%s`.`%s`", inst.Schema, t, r.template, t))
	}
	for _, s := range stmts {
		if _, err := r.db.ExecContext(ctx, s); err != nil {
			return errors.Wrapf(err, "prepare %s", inst.Schema)
		}
	}
	return nil
}

// Drop 删除实例 schema；实例被剔除时调用.
func (r *Resetter) Drop(ctx context.Context, inst Instance) error {
	if !identRe.MatchString(inst.Schema) {
		return errors.Errorf("invalid instance schema %q", inst.Schema)
	}
	_, err := r.db.ExecContext(ctx, fmt.Sprintf("DROP DATABASE IF EXISTS `%s`", inst.Schema))
	return errors.Wrapf(err, "drop %s", inst.Schema)
}

// Reset 依次克隆数据库、回填 Redis、调用 App 的 /__reset.
func (r *Resetter) Reset(ctx context.Context, inst Instance, seed int64, now time.Time) (Timings, error) {
	var tm Timings
	start := time.Now()
	err := r.resetMySQL(ctx, inst)
	// 拿到的是已经失效的连接时，换一个新连接重试一次；整表覆盖写，重试是安全的
	if isBadConn(err) {
		err = r.resetMySQL(ctx, inst)
	}
	if err != nil {
		return tm, err
	}
	tm.MySQL = time.Since(start)

	t := time.Now()
	if err := r.resetRedis(ctx, inst); err != nil {
		return tm, err
	}
	tm.Redis = time.Since(t)

	t = time.Now()
	if err := r.ResetApp(ctx, inst, seed, now); err != nil {
		return tm, err
	}
	tm.App = time.Since(t)
	tm.Total = time.Since(start)
	return tm, nil
}

func isBadConn(err error) bool {
	return errors.Is(err, driver.ErrBadConn) || errors.Is(err, mysql.ErrInvalidConn)
}

func (r *Resetter) resetMySQL(ctx context.Context, inst Instance) error {
	if !identRe.MatchString(inst.Schema) {
		return errors.Errorf("invalid instance schema %q", inst.Schema)
	}
	// SET FOREIGN_KEY_CHECKS 是会话级的，所有语句必须在同一个连接上执行
	conn, err := r.db.Conn(ctx)
	if err != nil {
		return errors.Wrap(err, "get mysql conn")
	}
	defer conn.Close()
	if _, err := conn.ExecContext(ctx, "SET FOREIGN_KEY_CHECKS = 0"); err != nil {
		return errors.Wrap(err, "disable fk checks")
	}
	defer func() { _, _ = conn.ExecContext(context.WithoutCancel(ctx), "SET FOREIGN_KEY_CHECKS = 1") }()
	for _, t := range r.tables {
		if _, err := conn.ExecContext(ctx, fmt.Sprintf("TRUNCATE TABLE `%s`.`%s`", inst.Schema, t)); err != nil {
			return errors.Wrapf(err, "truncate %s.%s", inst.Schema, t)
		}
		q := fmt.Sprintf("INSERT INTO `%s`.`%s` SELECT * FROM `%s`.`%s`", inst.Schema, t, r.template, t)
		if _, err := conn.ExecContext(ctx, q); err != nil {
			return errors.Wrapf(err, "copy %s.%s", inst.Schema, t)
		}
	}
	return nil
}

func (r *Resetter) resetRedis(ctx context.Context, inst Instance) error {
	opts := *r.redis
	opts.DB = inst.RedisDB
	rdb := redis.NewClient(&opts)
	defer rdb.Close()

	if err := rdb.FlushDB(ctx).Err(); err != nil {
		return errors.Wrapf(err, "flush redis db %d", inst.RedisDB)
	}
	if !slices.Contains(r.tables, RedisSeedTable) {
		return nil
	}
	rows, err := r.db.QueryContext(ctx,
		fmt.Sprintf("SELECT `key`, `field`, `value` FROM `%s`.`%s`", r.template, RedisSeedTable))
	if err != nil {
		return errors.Wrap(err, "read redis seed")
	}
	defer rows.Close()
	pipe := rdb.Pipeline()
	for rows.Next() {
		var k, f, v string
		if err := rows.Scan(&k, &f, &v); err != nil {
			return errors.Wrap(err, "scan redis seed")
		}
		pipe.HSet(ctx, k, f, v)
	}
	if err := rows.Err(); err != nil {
		return errors.Wrap(err, "read redis seed")
	}
	if _, err := pipe.Exec(ctx); err != nil && !errors.Is(err, redis.Nil) {
		return errors.Wrap(err, "backfill redis")
	}
	return nil
}

// ResetApp 只调用 App 的 /__reset 设定随机种子和冻结时间；租出实例时按任务的 seed 调用，开销只有一次 HTTP 请求.
func (r *Resetter) ResetApp(ctx context.Context, inst Instance, seed int64, now time.Time) error {
	q := url.Values{"seed": {strconv.FormatInt(seed, 10)}, "now": {now.Format("2006-01-02T15:04:05")}}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, inst.AppURL+"/__reset?"+q.Encode(), nil)
	if err != nil {
		return errors.Wrap(err, "build app reset request")
	}
	req.Header.Set("X-Reset-Token", inst.ResetToken)
	return r.expectOK(req, "app reset")
}

// Ready 是重置后的就绪检查：App 健康、CDP 可连（cdpHTTP 为空时跳过）、金丝雀 SQL 的行数与模板一致.
func (r *Resetter) Ready(ctx context.Context, inst Instance, cdpHTTP string) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, inst.AppURL+"/__health", nil)
	if err != nil {
		return errors.Wrap(err, "build health request")
	}
	if err := r.expectOK(req, "app health"); err != nil {
		return err
	}
	if cdpHTTP != "" {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, cdpHTTP+"/json/version", nil)
		if err != nil {
			return errors.Wrap(err, "build cdp request")
		}
		if err := r.expectOK(req, "cdp version"); err != nil {
			return err
		}
	}
	canary := r.tables[0]
	var got, want int64
	q := "SELECT COUNT(*) FROM `%s`.`%s`"
	if err := r.db.QueryRowContext(ctx, fmt.Sprintf(q, inst.Schema, canary)).Scan(&got); err != nil {
		return errors.Wrap(err, "canary sql")
	}
	if err := r.db.QueryRowContext(ctx, fmt.Sprintf(q, r.template, canary)).Scan(&want); err != nil {
		return errors.Wrap(err, "canary sql on template")
	}
	if got != want {
		return errors.Errorf("canary %s: %d rows, want %d", canary, got, want)
	}
	return nil
}

// Checksums 返回库里每张表的 CHECKSUM TABLE 结果，用于核对实例数据与模板一致.
func (r *Resetter) Checksums(ctx context.Context, schema string) (map[string]int64, error) {
	if !identRe.MatchString(schema) {
		return nil, errors.Errorf("invalid schema %q", schema)
	}
	out := make(map[string]int64, len(r.tables))
	for _, t := range r.tables {
		var name string
		var sum sql.NullInt64
		if err := r.db.QueryRowContext(ctx, fmt.Sprintf("CHECKSUM TABLE `%s`.`%s`", schema, t)).Scan(&name, &sum); err != nil {
			return nil, errors.Wrapf(err, "checksum %s.%s", schema, t)
		}
		out[t] = sum.Int64
	}
	return out, nil
}

func (r *Resetter) expectOK(req *http.Request, what string) error {
	resp, err := r.http.Do(req)
	if err != nil {
		return errors.Wrap(err, what)
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode != http.StatusOK {
		return errors.Errorf("%s: status %d", what, resp.StatusCode)
	}
	return nil
}
