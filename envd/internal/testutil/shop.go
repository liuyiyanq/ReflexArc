package testutil

import (
	"os"
	"strconv"
	"testing"
)

// ShopEnv describes a running shop-admin instance started by scripts/with-shop.sh.
type ShopEnv struct {
	URL       string
	Schema    string
	RedisDB   int
	Token     string
	MySQLDSN  string
	RedisAddr string
}

// Shop reads the environment variables set by scripts/with-shop.sh, skipping the test if unset.
func Shop(t testing.TB) ShopEnv {
	t.Helper()
	e := ShopEnv{
		URL:       os.Getenv("ENVD_SHOP_URL"),
		Schema:    os.Getenv("ENVD_SHOP_SCHEMA"),
		Token:     os.Getenv("ENVD_SHOP_TOKEN"),
		MySQLDSN:  os.Getenv("ENVD_MYSQL_DSN"),
		RedisAddr: os.Getenv("ENVD_REDIS_ADDR"),
	}
	if e.URL == "" || e.Schema == "" || e.MySQLDSN == "" || e.RedisAddr == "" {
		t.Skip("requires a shop-admin instance started via scripts/with-shop.sh")
	}
	db, err := strconv.Atoi(os.Getenv("ENVD_SHOP_REDIS_DB"))
	if err != nil {
		t.Fatalf("ENVD_SHOP_REDIS_DB: %v", err)
	}
	e.RedisDB = db
	return e
}
