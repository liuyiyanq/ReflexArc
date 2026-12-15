package verify

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"regexp"

	"github.com/chromedp/chromedp"
	"github.com/pkg/errors"
	"github.com/redis/go-redis/v9"
)

var schemaRe = regexp.MustCompile(`^[a-z0-9_]+$`)

// MySQL runs read-only verification queries against an instance schema.
type MySQL struct {
	DB     *sql.DB
	Schema string
}

// Query implements SQLRunner; NULL values are serialized as "NULL".
func (m MySQL) Query(ctx context.Context, query string) ([][]string, error) {
	if m.DB == nil {
		return nil, errors.New("db is nil")
	}
	if !schemaRe.MatchString(m.Schema) {
		return nil, errors.Errorf("invalid schema %q", m.Schema)
	}
	tx, err := m.DB.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return nil, errors.Wrap(err, "begin read-only tx")
	}
	defer func() { _ = tx.Rollback() }()
	if _, err := tx.ExecContext(ctx, fmt.Sprintf("USE `%s`", m.Schema)); err != nil {
		return nil, errors.Wrap(err, "use schema")
	}
	rows, err := tx.QueryContext(ctx, query)
	if err != nil {
		return nil, errors.Wrap(err, "query")
	}
	defer rows.Close()
	cols, err := rows.Columns()
	if err != nil {
		return nil, errors.Wrap(err, "columns")
	}
	var out [][]string
	for rows.Next() {
		raw := make([]sql.RawBytes, len(cols))
		ptrs := make([]any, len(cols))
		for i := range raw {
			ptrs[i] = &raw[i]
		}
		if err := rows.Scan(ptrs...); err != nil {
			return nil, errors.Wrap(err, "scan")
		}
		row := make([]string, len(cols))
		for i, v := range raw {
			if v == nil {
				row[i] = "NULL"
			} else {
				row[i] = string(v)
			}
		}
		out = append(out, row)
	}
	return out, errors.Wrap(rows.Err(), "rows")
}

// Redis reads from an instance's dedicated Redis DB.
type Redis struct {
	Client *redis.Client
}

// Get implements KVReader: reads a string key when field is empty, otherwise reads a hash field.
func (r Redis) Get(ctx context.Context, key, field string) (string, bool, error) {
	if r.Client == nil {
		return "", false, errors.New("redis client is nil")
	}
	var v string
	var err error
	if field == "" {
		v, err = r.Client.Get(ctx, key).Result()
	} else {
		v, err = r.Client.HGet(ctx, key, field).Result()
	}
	if errors.Is(err, redis.Nil) {
		return "", false, nil
	}
	if err != nil {
		return "", false, errors.Wrap(err, "redis get")
	}
	return v, true, nil
}

// Chrome reads the current URL and evaluates selector assertions on a page attached by sandbox.AttachPage.
type Chrome struct {
	Tab context.Context
}

// URL implements PageReader.
func (c Chrome) URL(ctx context.Context) (string, error) {
	tab, cancel := mergeCancel(c.Tab, ctx)
	defer cancel()
	u, err := chromedp.Run(tab, chromedp.Location())
	return u, errors.Wrap(err, "location")
}

// Find implements PageReader.
func (c Chrome) Find(ctx context.Context, selector, text string) (bool, error) {
	tab, cancel := mergeCancel(c.Tab, ctx)
	defer cancel()
	sel, _ := json.Marshal(selector)
	txt, _ := json.Marshal(text)
	js := fmt.Sprintf(`(() => {
	  let els;
	  try { els = [...document.querySelectorAll(%s)]; } catch (e) { return null; }
	  const t = %s;
	  return els.some(e => !t || (e.innerText || e.value || '').includes(t));
	})()`, sel, txt)
	found, err := chromedp.Run(tab, chromedp.Evaluate[*bool](js))
	if err != nil {
		return false, errors.Wrap(err, "evaluate selector")
	}
	if found == nil {
		return false, errors.Errorf("invalid selector %q", selector)
	}
	return *found, nil
}

func mergeCancel(tab, ctx context.Context) (context.Context, context.CancelFunc) {
	merged, cancel := context.WithCancel(tab)
	stop := context.AfterFunc(ctx, cancel)
	return merged, func() {
		stop()
		cancel()
	}
}
