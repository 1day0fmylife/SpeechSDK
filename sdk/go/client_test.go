package speechkit

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestClient(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer key" {
			t.Error("auth")
		}
		switch r.URL.Path {
		case "/v1/sessions":
			w.WriteHeader(201)
			fmt.Fprint(w, `{"session_id":"abc","next_seq":0}`)
		case "/v1/sessions/abc/chunks/0":
			fmt.Fprint(w, `{"next_seq":1,"text_delta":"test"}`)
		case "/v1/sessions/abc/finish":
			fmt.Fprint(w, `{"text":"test","final":true}`)
		default:
			w.WriteHeader(404)
		}
	}))
	defer srv.Close()
	c := New(srv.URL, "key")
	ctx := context.Background()
	s, e := c.Start(ctx, "kk")
	if e != nil {
		t.Fatal(e)
	}
	d, e := c.Send(ctx, &s, []byte{0, 0})
	if e != nil || d.Text != "test" || s.Next != 1 {
		t.Fatal(d, e)
	}
	r, e := c.Finish(ctx, s)
	if e != nil || !r.Final {
		t.Fatal(r, e)
	}
}
