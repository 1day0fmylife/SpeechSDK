package speechkit

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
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

func TestSpeechError(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/busy":
			w.Header().Set("Retry-After", "2")
			w.WriteHeader(429)
			fmt.Fprint(w, `{"detail":"capacity_exhausted"}`)
		case "/conflict":
			w.WriteHeader(409)
			fmt.Fprint(w, `{"detail":"unexpected_sequence"}`)
		case "/plain":
			w.WriteHeader(500)
			fmt.Fprint(w, `not json`)
		}
	}))
	defer srv.Close()
	c := New(srv.URL, "key")
	ctx := context.Background()

	err := c.call(ctx, "GET", "/busy", "", nil, nil)
	se, ok := err.(*SpeechError)
	if !ok {
		t.Fatalf("expected *SpeechError, got %T", err)
	}
	if se.StatusCode != 429 || se.Code != "capacity_exhausted" || !se.Retryable || se.RetryAfter != 2*time.Second {
		t.Fatalf("bad error: %+v", se)
	}

	err = c.call(ctx, "GET", "/conflict", "", nil, nil)
	se = err.(*SpeechError)
	if se.StatusCode != 409 || se.Code != "unexpected_sequence" || se.Retryable || se.RetryAfter != 0 {
		t.Fatalf("bad error: %+v", se)
	}

	err = c.call(ctx, "GET", "/plain", "", nil, nil)
	se = err.(*SpeechError)
	if se.StatusCode != 500 || se.Code != "" || se.Message == "" {
		t.Fatalf("bad error: %+v", se)
	}
}

func TestClientIDHeader(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("X-Client-Id") != "app-a" {
			t.Error("missing X-Client-Id")
		}
		w.WriteHeader(201)
		fmt.Fprint(w, `{"session_id":"abc","next_seq":0}`)
	}))
	defer srv.Close()
	c := New(srv.URL, "key")
	c.ClientID = "app-a"
	if _, err := c.Start(context.Background(), "auto"); err != nil {
		t.Fatal(err)
	}
}
