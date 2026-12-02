package speechkit

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

type Client struct {
	BaseURL, Token string
	HTTP           *http.Client
}
type Session struct {
	ID     string `json:"session_id"`
	Next   int    `json:"next_seq"`
	Model  string `json:"model"`
	Engine string `json:"engine"`
}
type Delta struct {
	Seq  int    `json:"seq"`
	Next int    `json:"next_seq"`
	Raw  string `json:"raw_delta"`
	Text string `json:"text_delta"`
}
type Result struct {
	Raw     string `json:"raw"`
	Text    string `json:"text"`
	AudioMS int    `json:"audio_ms"`
	Final   bool   `json:"final"`
}

func New(baseURL, token string) *Client {
	return &Client{strings.TrimRight(baseURL, "/"), token, &http.Client{Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}
func (c *Client) call(ctx context.Context, method, path, typ string, body []byte, out any) error {
	req, err := http.NewRequestWithContext(ctx, method, c.BaseURL+path, bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+c.Token)
	if typ != "" {
		req.Header.Set("Content-Type", typ)
	}
	res, err := c.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode < 200 || res.StatusCode >= 300 {
		return fmt.Errorf("speechkit HTTP %d", res.StatusCode)
	}
	if out == nil {
		return nil
	}
	return json.NewDecoder(io.LimitReader(res.Body, 8<<20)).Decode(out)
}
func (c *Client) Start(ctx context.Context, language string) (Session, error) {
	var s Session
	b, _ := json.Marshal(map[string]string{"language": language})
	err := c.call(ctx, "POST", "/v1/sessions", "application/json", b, &s)
	return s, err
}

// Send sequentially. Retrying the same sequence with identical PCM is safe for the most recent packet.
func (c *Client) Send(ctx context.Context, s *Session, pcm []byte) (Delta, error) {
	var d Delta
	err := c.call(ctx, "PUT", fmt.Sprintf("/v1/sessions/%s/chunks/%d", s.ID, s.Next), "application/octet-stream", pcm, &d)
	if err == nil {
		s.Next = d.Next
	}
	return d, err
}
func (c *Client) Finish(ctx context.Context, s Session) (Result, error) {
	var r Result
	err := c.call(ctx, "POST", "/v1/sessions/"+s.ID+"/finish", "", nil, &r)
	return r, err
}
func (c *Client) Abort(ctx context.Context, s Session) error {
	return c.call(ctx, "DELETE", "/v1/sessions/"+s.ID, "", nil, nil)
}
