package testutil

import "os"

func isCI() bool { return os.Getenv("CI") != "" }

func envChrome() string { return os.Getenv("ENVD_CHROME") }
