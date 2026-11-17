// Package main 是任务定义的校验命令：检查 YAML 格式和字段，可选地在模板库上试跑每条 SQL.
//
//	cd envd && go run ./cmd/taskcheck ../apps/shop-admin/tasks
//	cd envd && go run ./cmd/taskcheck -mysql "root:pw@tcp(127.0.0.1:3306)/" ../apps/shop-admin/tasks
package main

import (
	"context"
	"database/sql"
	"flag"
	"fmt"
	"os"
	"sort"

	_ "github.com/go-sql-driver/mysql"

	"github.com/liuyiyanq/ReflexArc/envd/internal/verify"
)

func main() {
	dsn := flag.String("mysql", "", "MySQL 连接串；设置后在各任务的模板 schema 上只读试跑 sql 判定")
	flag.Parse()
	if flag.NArg() == 0 {
		fmt.Fprintln(os.Stderr, "用法：taskcheck [-mysql DSN] <任务目录>...")
		os.Exit(2)
	}
	failed := false
	for _, dir := range flag.Args() {
		tasks, err := verify.LoadDir(dir)
		if err != nil {
			fmt.Fprintf(os.Stderr, "%s: %v\n", dir, err)
			failed = true
			continue
		}
		fmt.Printf("%s: %d 个任务格式正确\n", dir, len(tasks))
		if *dsn != "" && !dryRun(*dsn, tasks) {
			failed = true
		}
	}
	if failed {
		os.Exit(1)
	}
}

// dryRun 在模板 schema 上执行每条 sql 判定，只检查能否执行，不比较期望值.
func dryRun(dsn string, tasks map[string]*verify.Task) bool {
	db, err := sql.Open("mysql", dsn)
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return false
	}
	defer db.Close()
	ids := make([]string, 0, len(tasks))
	for id := range tasks {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	ok, n := true, 0
	ctx := context.Background()
	for _, id := range ids {
		t := tasks[id]
		runner := verify.MySQL{DB: db, Schema: t.Fixture}
		checks := append([]verify.Check{}, t.Checks...)
		for _, m := range t.Milestones {
			checks = append(checks, m.Check)
		}
		for _, c := range checks {
			if c.Type != verify.TypeSQL {
				continue
			}
			n++
			if _, err := runner.Query(ctx, c.Query); err != nil {
				fmt.Fprintf(os.Stderr, "%s: %v\n  %s\n", id, err, c.Query)
				ok = false
			}
		}
	}
	if ok {
		fmt.Printf("  %d 条 sql 判定都能在模板上执行\n", n)
	}
	return ok
}
