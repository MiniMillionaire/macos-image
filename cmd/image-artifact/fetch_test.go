package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/pem"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestPrivateDownloadDoesNotExposeRedirectOrPublishUnverifiedBytes(t *testing.T) {
	body := []byte("verified archive")
	digest := sha256.Sum256(body)
	for _, mode := range []string{"success", "redirect", "corrupt", "truncated"} {
		t.Run(mode, func(t *testing.T) {
			server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if mode == "redirect" {
					http.Redirect(w, r, "http://private-mirror.invalid/secret/archive", http.StatusFound)
					return
				}
				w.Header().Set("Content-Length", fmt.Sprint(len(body)))
				switch mode {
				case "corrupt":
					w.Write([]byte(strings.Repeat("x", len(body))))
				case "truncated":
					w.Write(body[:3])
				default:
					w.Write(body)
				}
			}))
			defer server.Close()
			directory := t.TempDir()
			ca := filepath.Join(directory, "ca.pem")
			if err := os.WriteFile(ca, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: server.Certificate().Raw}), 0600); err != nil {
				t.Fatal(err)
			}
			output := filepath.Join(directory, "archive.xip")
			t.Setenv("TEST_PRIVATE_ARCHIVE_URL", server.URL+"/secret/archive")
			err := fetch(context.Background(), []string{"--url-env", "TEST_PRIVATE_ARCHIVE_URL", "--output", output,
				"--sha256", hex.EncodeToString(digest[:]), "--size", fmt.Sprint(len(body)), "--ca-file", ca})
			if mode == "success" {
				if err != nil {
					t.Fatal(err)
				}
				actual, err := os.ReadFile(output)
				if err != nil || string(actual) != string(body) {
					t.Fatalf("downloaded archive: %q, %v", actual, err)
				}
				return
			}
			if err == nil {
				t.Fatal("unverified download succeeded")
			}
			for _, secret := range []string{server.URL, "private-mirror.invalid", "/secret/"} {
				if strings.Contains(err.Error(), secret) {
					t.Fatalf("download error exposed its private source: %v", err)
				}
			}
			if _, err := os.Stat(output); !os.IsNotExist(err) {
				t.Fatalf("failed download published an archive: %v", err)
			}
			partials, err := filepath.Glob(filepath.Join(directory, ".download-*"))
			if err != nil || len(partials) != 0 {
				t.Fatalf("failed download retained partials: %v, %v", partials, err)
			}
		})
	}
}
