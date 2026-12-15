// Package main validates task definitions: checks YAML syntax and fields, and optionally dry-runs every SQL check against the template schema.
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
	dsn := flag.String("mysql", "", "MySQL DSN; when set, dry-run each SQL check read-only against its task's template schema")
	flag.Parse()
	if flag.NArg() == 0 {
		fmt.Fprintln(os.Stderr, "usage: taskcheck [-mysql DSN] <tasks-dir>...")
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
		fmt.Printf("%s: %d tasks valid\n", dir, len(tasks))
		if *dsn != "" && !dryRun(*dsn, tasks) {
			failed = true
		}
	}
	if failed {
		os.Exit(1)
	}
}

// dryRun executes each SQL check against the template schema, verifying only that it runs without comparing expected values.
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
		fmt.Printf("  all %d sql checks executed on template\n", n)
	}
	return ok
}
