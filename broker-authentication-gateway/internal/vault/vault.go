// Package vault is the gateway's local encrypted secret store.
//
// One vault file holds the secrets for exactly one mode. Records are sealed
// with AES-256-GCM under a key derived for that mode, and the mode and record
// ID are bound in as additional authenticated data. A record copied from the
// sandbox vault into the live vault therefore fails to decrypt.
package vault

import (
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hkdf"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

const (
	fileSchema = "bag.vault/v1"
	// KeySize is the size in bytes of a raw vault key.
	KeySize = 32
	// DefaultPBKDF2Iterations follows current OWASP guidance for
	// PBKDF2-HMAC-SHA256.
	DefaultPBKDF2Iterations = 600_000
	minPassphraseLen        = 12
	checkPlaintext          = "bag-vault-key-check"
)

// ErrNotFound is returned when a record does not exist.
var ErrNotFound = errors.New("vault: record not found")

// Vault stores opaque secret payloads for a single mode.
type Vault interface {
	Mode() contract.Mode
	Put(ctx context.Context, id string, payload []byte) error
	Get(ctx context.Context, id string) ([]byte, error)
	Delete(ctx context.Context, id string) error
	Len(ctx context.Context) (int, error)
	// Kind names the key source, for health output.
	Kind() string
}

// KeySource says where the vault key comes from. Exactly one field is set.
type KeySource struct {
	// KeyFile is a file holding a base64 32-byte key, readable only by the owner.
	KeyFile string
	// Passphrase derives the key with PBKDF2-HMAC-SHA256.
	Passphrase string
	// Iterations overrides the PBKDF2 work factor for new vaults; zero means
	// DefaultPBKDF2Iterations.
	Iterations int
}

type fileHeader struct {
	Schema  string            `json:"schema"`
	Mode    contract.Mode     `json:"mode"`
	KDF     kdfParams         `json:"kdf"`
	Check   string            `json:"check"`
	Records map[string]sealed `json:"records"`
	Meta    map[string]string `json:"meta,omitempty"`
}

type kdfParams struct {
	Name       string `json:"name"`
	Salt       string `json:"salt"`
	Iterations int    `json:"iterations,omitempty"`
}

type sealed struct {
	Nonce      string    `json:"nonce"`
	Ciphertext string    `json:"ciphertext"`
	StoredAt   time.Time `json:"stored_at"`
}

// File is a Vault backed by one encrypted file.
type File struct {
	mu   sync.Mutex
	path string
	mode contract.Mode
	kind string
	aead cipher.AEAD
	hdr  fileHeader
	now  func() time.Time
}

// Open opens or creates the vault for mode under dir. It fails closed when the
// key is wrong, the file belongs to another mode, or permissions are too loose.
func Open(dir string, mode contract.Mode, src KeySource, now func() time.Time) (*File, error) {
	if !mode.Valid() {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "vault: unknown mode %q", mode)
	}
	if now == nil {
		now = time.Now
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, contract.Wrap(contract.CodeVault, err, "vault: cannot create directory")
	}
	ikm, kind, err := src.material()
	if err != nil {
		return nil, err
	}
	f := &File{path: filepath.Join(dir, "vault-"+string(mode)+".json"), mode: mode, kind: kind, now: now}

	data, err := os.ReadFile(f.path)
	switch {
	case errors.Is(err, os.ErrNotExist):
		salt := make([]byte, 16)
		if _, err := io.ReadFull(rand.Reader, salt); err != nil {
			return nil, contract.Wrap(contract.CodeVault, err, "vault: cannot generate salt")
		}
		f.hdr = fileHeader{Schema: fileSchema, Mode: mode, Records: map[string]sealed{}}
		f.hdr.KDF = kdfParams{Name: kind, Salt: base64.StdEncoding.EncodeToString(salt)}
		if kind == kdfPassphrase {
			f.hdr.KDF.Iterations = src.Iterations
			if f.hdr.KDF.Iterations == 0 {
				f.hdr.KDF.Iterations = DefaultPBKDF2Iterations
			}
		}
		if err := f.deriveKey(ikm); err != nil {
			return nil, err
		}
		check, err := f.seal("\x00check", []byte(checkPlaintext))
		if err != nil {
			return nil, err
		}
		f.hdr.Check = check.Nonce + "." + check.Ciphertext
		if err := f.persist(); err != nil {
			return nil, err
		}
		return f, nil
	case err != nil:
		return nil, contract.Wrap(contract.CodeVault, err, "vault: cannot read vault file")
	}

	if err := checkOwnerOnly(f.path); err != nil {
		return nil, err
	}
	if err := json.Unmarshal(data, &f.hdr); err != nil {
		return nil, contract.Errorf(contract.CodeVault, "vault: file is corrupt")
	}
	if f.hdr.Schema != fileSchema {
		return nil, contract.Errorf(contract.CodeVault, "vault: unsupported schema %q", f.hdr.Schema)
	}
	if f.hdr.Mode != mode {
		return nil, contract.Errorf(contract.CodeModeMismatch, "vault: file belongs to mode %q, not %q", f.hdr.Mode, mode)
	}
	if f.hdr.KDF.Name != kind {
		return nil, contract.Errorf(contract.CodeVault, "vault: file was created with key source %q, not %q", f.hdr.KDF.Name, kind)
	}
	if f.hdr.Records == nil {
		f.hdr.Records = map[string]sealed{}
	}
	if err := f.deriveKey(ikm); err != nil {
		return nil, err
	}
	nonce, ct, ok := strings.Cut(f.hdr.Check, ".")
	if !ok {
		return nil, contract.Errorf(contract.CodeVault, "vault: file is corrupt")
	}
	plain, err := f.open("\x00check", sealed{Nonce: nonce, Ciphertext: ct})
	if err != nil || string(plain) != checkPlaintext {
		return nil, contract.Errorf(contract.CodeVault, "vault: wrong key for this vault")
	}
	return f, nil
}

const (
	kdfKeyFile    = "keyfile-hkdf-sha256"
	kdfPassphrase = "pbkdf2-hmac-sha256"
)

func (s KeySource) material() ([]byte, string, error) {
	switch {
	case s.KeyFile != "" && s.Passphrase != "":
		return nil, "", contract.Errorf(contract.CodeConfigInvalid, "vault: set a key file or a passphrase, not both")
	case s.KeyFile != "":
		if err := checkOwnerOnly(s.KeyFile); err != nil {
			return nil, "", err
		}
		raw, err := os.ReadFile(s.KeyFile)
		if err != nil {
			return nil, "", contract.Wrap(contract.CodeVault, err, "vault: cannot read key file")
		}
		key, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(raw)))
		if err != nil || len(key) != KeySize {
			return nil, "", contract.Errorf(contract.CodeConfigInvalid, "vault: key file must hold a base64 %d-byte key", KeySize)
		}
		return key, kdfKeyFile, nil
	case s.Passphrase != "":
		if len(s.Passphrase) < minPassphraseLen {
			return nil, "", contract.Errorf(contract.CodeConfigInvalid, "vault: passphrase must be at least %d characters", minPassphraseLen)
		}
		return []byte(s.Passphrase), kdfPassphrase, nil
	default:
		return nil, "", contract.Errorf(contract.CodeConfigInvalid, "vault: no key source configured")
	}
}

// deriveKey turns key material into the per-mode AES-256-GCM key.
func (f *File) deriveKey(ikm []byte) error {
	salt, err := base64.StdEncoding.DecodeString(f.hdr.KDF.Salt)
	if err != nil || len(salt) < 16 {
		return contract.Errorf(contract.CodeVault, "vault: file is corrupt")
	}
	if f.hdr.KDF.Name == kdfPassphrase {
		if f.hdr.KDF.Iterations < 1 {
			return contract.Errorf(contract.CodeVault, "vault: file is corrupt")
		}
		ikm, err = pbkdf2.Key(sha256.New, string(ikm), salt, f.hdr.KDF.Iterations, KeySize)
		if err != nil {
			return contract.Wrap(contract.CodeVault, err, "vault: key derivation failed")
		}
	}
	key, err := hkdf.Key(sha256.New, ikm, salt, "bag/vault/v1/"+string(f.mode), KeySize)
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: key derivation failed")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cipher setup failed")
	}
	f.aead, err = cipher.NewGCM(block)
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cipher setup failed")
	}
	return nil
}

func (f *File) aad(id string) []byte {
	return []byte(fileSchema + "|" + string(f.mode) + "|" + id)
}

func (f *File) seal(id string, plain []byte) (sealed, error) {
	nonce := make([]byte, f.aead.NonceSize())
	if _, err := io.ReadFull(rand.Reader, nonce); err != nil {
		return sealed{}, contract.Wrap(contract.CodeVault, err, "vault: cannot generate nonce")
	}
	ct := f.aead.Seal(nil, nonce, plain, f.aad(id))
	return sealed{
		Nonce:      base64.StdEncoding.EncodeToString(nonce),
		Ciphertext: base64.StdEncoding.EncodeToString(ct),
		StoredAt:   f.now().UTC(),
	}, nil
}

func (f *File) open(id string, rec sealed) ([]byte, error) {
	nonce, err1 := base64.StdEncoding.DecodeString(rec.Nonce)
	ct, err2 := base64.StdEncoding.DecodeString(rec.Ciphertext)
	if err1 != nil || err2 != nil || len(nonce) != f.aead.NonceSize() {
		return nil, contract.Errorf(contract.CodeVault, "vault: record is corrupt")
	}
	plain, err := f.aead.Open(nil, nonce, ct, f.aad(id))
	if err != nil {
		return nil, contract.Errorf(contract.CodeVault, "vault: record failed authentication")
	}
	return plain, nil
}

// persist writes the vault atomically with owner-only permissions.
func (f *File) persist() error {
	data, err := json.MarshalIndent(f.hdr, "", "  ")
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cannot encode vault")
	}
	return WriteFileAtomic(f.path, data, 0o600)
}

// Mode implements Vault.
func (f *File) Mode() contract.Mode { return f.mode }

// Kind implements Vault.
func (f *File) Kind() string { return "encrypted-file/" + f.kind }

// Put implements Vault.
func (f *File) Put(_ context.Context, id string, payload []byte) error {
	if id == "" || strings.HasPrefix(id, "\x00") {
		return contract.Errorf(contract.CodeInvalidInput, "vault: invalid record id")
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	rec, err := f.seal(id, payload)
	if err != nil {
		return err
	}
	prev, had := f.hdr.Records[id]
	f.hdr.Records[id] = rec
	if err := f.persist(); err != nil {
		if had {
			f.hdr.Records[id] = prev
		} else {
			delete(f.hdr.Records, id)
		}
		return err
	}
	return nil
}

// Get implements Vault.
func (f *File) Get(_ context.Context, id string) ([]byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	rec, ok := f.hdr.Records[id]
	if !ok {
		return nil, ErrNotFound
	}
	return f.open(id, rec)
}

// Delete implements Vault. Deleting a missing record is not an error.
func (f *File) Delete(_ context.Context, id string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	prev, ok := f.hdr.Records[id]
	if !ok {
		return nil
	}
	delete(f.hdr.Records, id)
	if err := f.persist(); err != nil {
		f.hdr.Records[id] = prev
		return err
	}
	return nil
}

// Len implements Vault.
func (f *File) Len(context.Context) (int, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return len(f.hdr.Records), nil
}

// GenerateKey returns a new random key in the key-file encoding.
func GenerateKey() (string, error) {
	key := make([]byte, KeySize)
	if _, err := io.ReadFull(rand.Reader, key); err != nil {
		return "", fmt.Errorf("vault: cannot generate key: %w", err)
	}
	return base64.StdEncoding.EncodeToString(key), nil
}

// WriteKeyFile creates a new key file, refusing to overwrite an existing one.
func WriteKeyFile(path string) error {
	key, err := GenerateKey()
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cannot create key directory")
	}
	fh, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o600)
	if err != nil {
		if errors.Is(err, os.ErrExist) {
			return contract.Errorf(contract.CodeConflict, "vault: key file already exists; refusing to overwrite it")
		}
		return contract.Wrap(contract.CodeVault, err, "vault: cannot create key file")
	}
	defer fh.Close()
	if _, err := fh.WriteString(key + "\n"); err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cannot write key file")
	}
	return fh.Sync()
}

// checkOwnerOnly rejects files that group or others can access.
func checkOwnerOnly(path string) error {
	info, err := os.Stat(path)
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "vault: cannot stat %s", filepath.Base(path))
	}
	if info.Mode().Perm()&0o077 != 0 {
		return contract.Errorf(contract.CodeVault, "vault: %s must not be accessible by group or others (chmod 600)", filepath.Base(path))
	}
	return nil
}

// WriteFileAtomic writes data to path through a temporary file and rename, so a
// crash never leaves a half-written file.
func WriteFileAtomic(path string, data []byte, perm os.FileMode) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".tmp-*")
	if err != nil {
		return contract.Wrap(contract.CodeVault, err, "cannot create temporary file")
	}
	name := tmp.Name()
	cleanup := func() { tmp.Close(); os.Remove(name) }
	if err := tmp.Chmod(perm); err != nil {
		cleanup()
		return contract.Wrap(contract.CodeVault, err, "cannot set file permissions")
	}
	if _, err := tmp.Write(data); err != nil {
		cleanup()
		return contract.Wrap(contract.CodeVault, err, "cannot write file")
	}
	if err := tmp.Sync(); err != nil {
		cleanup()
		return contract.Wrap(contract.CodeVault, err, "cannot sync file")
	}
	if err := tmp.Close(); err != nil {
		os.Remove(name)
		return contract.Wrap(contract.CodeVault, err, "cannot close file")
	}
	if err := os.Rename(name, path); err != nil {
		os.Remove(name)
		return contract.Wrap(contract.CodeVault, err, "cannot replace file")
	}
	return nil
}
