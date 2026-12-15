package reset

import (
	"database/sql/driver"
	"testing"

	"github.com/go-sql-driver/mysql"
	"github.com/pkg/errors"
	"github.com/stretchr/testify/assert"
)

func Test_isBadConn(t *testing.T) {
	tests := []struct {
		name string
		err  error
		want bool
	}{
		{name: "nil", err: nil, want: false},
		{name: "wrapped ErrBadConn", err: errors.Wrap(driver.ErrBadConn, "copy env_1.orders"), want: true},
		{name: "wrapped ErrInvalidConn", err: errors.Wrap(mysql.ErrInvalidConn, "disable fk checks"), want: true},
		{name: "other error", err: errors.New("table not found"), want: false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			assert.Equal(t, tt.want, isBadConn(tt.err))
		})
	}
}
