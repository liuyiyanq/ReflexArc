package testutil

import (
	"os"
	"strconv"
	"testing"
)

// ShopEnv 是 scripts/with-shop.sh 起好的 shop-admin 实例.
type ShopEnv struct {
	URL       string
	Schema    string
	RedisDB   int
	Token     string
	MySQLDSN  string
	RedisAddr string
}

// Shop 读取 scripts/with-shop.sh 设置的环境变量；没有设置时跳过测试.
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
		t.Skip("需要 scripts/with-shop.sh 起好的 shop-admin")
	}
	db, err := strconv.Atoi(os.Getenv("ENVD_SHOP_REDIS_DB"))
	if err != nil {
		t.Fatalf("ENVD_SHOP_REDIS_DB: %v", err)
	}
	e.RedisDB = db
	return e
}
