package storage

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"hash/crc32"
	"io"
	"os"
	"path/filepath"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

var trecMagic = [8]byte{'T', 'R', 'E', 'C', 0x00, 0x01, 0x00, 0x00}

// WriteBinarySegment writes an immutable, CRC32-framed, SHA-256-verified compact binary (.trec) segment.
// Binary records encode all RecordedEvent fields losslessly without JSON parsing overhead on read.
func WriteBinarySegment(path, segmentID string, events []domain.RecordedEvent, opts SegmentWriterOptions) (domain.SegmentRef, []domain.RecordedEvent, error) {
	if len(events) == 0 {
		return domain.SegmentRef{}, nil, domain.NewError(domain.ErrInvalidInput, "cannot write empty binary segment")
	}
	sealed, err := prepareAndSealEvents(events, opts)
	if err != nil {
		return domain.SegmentRef{}, nil, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to create binary segment directory", err)
	}
	tmpPath := path + ".tmp"
	f, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to open temp binary segment", err)
	}
	defer func() {
		_ = f.Close()
		_ = os.Remove(tmpPath)
	}()

	hasher := sha256.New()
	bw := bufio.NewWriterSize(io.MultiWriter(f, hasher), 64*1024)
	var written int64

	var header [16]byte
	copy(header[:8], trecMagic[:])
	binary.LittleEndian.PutUint64(header[8:16], uint64(len(sealed)))
	n, err := bw.Write(header[:])
	if err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to write binary header", err)
	}
	written += int64(n)

	var frameBuf bytes.Buffer
	var frameHdr [8]byte
	for _, ev := range sealed {
		frameBuf.Reset()
		encodeEventBinary(&frameBuf, ev)
		payload := frameBuf.Bytes()
		binary.LittleEndian.PutUint32(frameHdr[0:4], uint32(len(payload)))
		binary.LittleEndian.PutUint32(frameHdr[4:8], crc32.ChecksumIEEE(payload))
		n1, err := bw.Write(frameHdr[:])
		if err != nil {
			return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to write frame header", err)
		}
		n2, err := bw.Write(payload)
		if err != nil {
			return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to write frame payload", err)
		}
		written += int64(n1 + n2)
	}
	if err := bw.Flush(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to flush binary segment", err)
	}
	if err := f.Sync(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to sync binary segment", err)
	}
	if err := f.Close(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to close binary segment", err)
	}
	if err := os.Rename(tmpPath, path); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to finalize binary segment", err)
	}
	ref := buildSegmentRef(segmentID, filepath.Base(path), domain.SchemaBinaryFormat, sealed, written, hex.EncodeToString(hasher.Sum(nil)))
	return ref, sealed, nil
}

// ReadBinarySegment reads, CRC32-verifies, and hash-chain-verifies a .trec binary segment.
func ReadBinarySegment(path string, expected *domain.SegmentRef, allowPrivate bool) ([]domain.RecordedEvent, string, error) {
	return readBinarySegmentInternal(path, expected, allowPrivate, true)
}

// ReadBinarySegmentFast reads a .trec binary segment verifying file SHA-256 and per-frame CRC32
// (and optionally re-hashing every JSON record when verifyRecordHashes is true).
func ReadBinarySegmentFast(path string, expected *domain.SegmentRef, allowPrivate bool) ([]domain.RecordedEvent, string, error) {
	return readBinarySegmentInternal(path, expected, allowPrivate, false)
}

func readBinarySegmentInternal(path string, expected *domain.SegmentRef, allowPrivate, verifyJSONRecordHash bool) ([]domain.RecordedEvent, string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, "", domain.WrapError(domain.ErrSourceUnavailable, "failed to open binary segment", err)
	}
	defer f.Close()

	hasher := sha256.New()
	br := bufio.NewReaderSize(io.TeeReader(f, hasher), 64*1024)

	var header [16]byte
	if _, err := io.ReadFull(br, header[:]); err != nil {
		return nil, "", domain.WrapError(domain.ErrInvalidInput, "truncated binary segment header", err)
	}
	if !bytes.Equal(header[:8], trecMagic[:]) {
		return nil, "", domain.NewError(domain.ErrInvalidInput, "invalid binary segment magic header")
	}
	count := binary.LittleEndian.Uint64(header[8:16])
	if count == 0 || count > 50_000_000 {
		return nil, "", domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid binary segment event count %d", count))
	}

	events := make([]domain.RecordedEvent, 0, count)
	prevHash := domain.GenesisHash
	if expected != nil && expected.ChainPrevHash != "" {
		prevHash = expected.ChainPrevHash
	}
	var prevOrd uint64
	var frameHdr [8]byte
	var buf []byte

	for i := uint64(0); i < count; i++ {
		if _, err := io.ReadFull(br, frameHdr[:]); err != nil {
			return nil, "", domain.WrapError(domain.ErrInvalidInput, fmt.Sprintf("truncated frame header at record %d", i+1), err)
		}
		length := binary.LittleEndian.Uint32(frameHdr[0:4])
		wantCRC := binary.LittleEndian.Uint32(frameHdr[4:8])
		if length == 0 || length > 4*1024*1024 {
			return nil, "", domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid frame length %d", length))
		}
		if uint32(cap(buf)) < length {
			buf = make([]byte, length)
		} else {
			buf = buf[:length]
		}
		if _, err := io.ReadFull(br, buf); err != nil {
			return nil, "", domain.WrapError(domain.ErrInvalidInput, fmt.Sprintf("truncated frame body at record %d", i+1), err)
		}
		if crc32.ChecksumIEEE(buf) != wantCRC {
			return nil, "", domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("CRC32 mismatch at record %d", i+1))
		}
		ev, err := decodeEventBinary(buf)
		if err != nil {
			return nil, "", err
		}
		if verifyJSONRecordHash {
			if err := verifyEventInChain(ev, prevHash, prevOrd, allowPrivate); err != nil {
				return nil, "", err
			}
		} else {
			if err := ev.Validate(allowPrivate); err != nil {
				return nil, "", err
			}
			if prevOrd > 0 && ev.Ordinal <= prevOrd {
				return nil, "", domain.NewError(domain.ErrOrderViolation, fmt.Sprintf("non-monotonic ordinal %d after %d", ev.Ordinal, prevOrd))
			}
			if ev.PrevHash != prevHash {
				return nil, "", domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("hash chain broken at ordinal %d", ev.Ordinal))
			}
		}
		prevHash = ev.RecordHash
		prevOrd = ev.Ordinal
		events = append(events, ev)
	}

	// Ensure no trailing garbage bytes exist.
	var extra [1]byte
	if n, _ := br.Read(extra[:]); n > 0 {
		return nil, "", domain.NewError(domain.ErrChecksumMismatch, "unexpected trailing bytes in binary segment")
	}

	fileDigest := hex.EncodeToString(hasher.Sum(nil))
	if expected != nil {
		if err := verifySegmentAgainstRef(events, fileDigest, *expected); err != nil {
			return nil, "", err
		}
	}
	return events, fileDigest, nil
}

func putString(b *bytes.Buffer, s string) {
	var lenBuf [4]byte
	binary.LittleEndian.PutUint32(lenBuf[:], uint32(len(s)))
	b.Write(lenBuf[:])
	b.WriteString(s)
}

func putOptInt64(b *bytes.Buffer, v *int64) {
	if v == nil {
		b.WriteByte(0)
		return
	}
	b.WriteByte(1)
	var buf [8]byte
	binary.LittleEndian.PutUint64(buf[:], uint64(*v))
	b.Write(buf[:])
}

func putOptUint64(b *bytes.Buffer, v *uint64) {
	if v == nil {
		b.WriteByte(0)
		return
	}
	b.WriteByte(1)
	var buf [8]byte
	binary.LittleEndian.PutUint64(buf[:], *v)
	b.Write(buf[:])
}

func putOptTime(b *bytes.Buffer, t *time.Time) {
	if t == nil {
		b.WriteByte(0)
		return
	}
	b.WriteByte(1)
	var buf [8]byte
	binary.LittleEndian.PutUint64(buf[:], uint64(t.UTC().UnixNano()))
	b.Write(buf[:])
}

func putUint64(b *bytes.Buffer, v uint64) {
	var buf [8]byte
	binary.LittleEndian.PutUint64(buf[:], v)
	b.Write(buf[:])
}

func encodeEventBinary(b *bytes.Buffer, ev domain.RecordedEvent) {
	putString(b, ev.SchemaVersion)
	putString(b, ev.ID)
	putUint64(b, ev.Ordinal)
	putOptTime(b, ev.EventTS)
	putUint64(b, uint64(ev.ReceiveTS.UTC().UnixNano()))
	putUint64(b, uint64(ev.IngestTS.UTC().UnixNano()))
	putOptUint64(b, ev.SourceSeq)
	putString(b, ev.Source)
	putString(b, ev.Instrument)
	putString(b, ev.EffectiveDate)
	putString(b, string(ev.ExecutionMode))
	putString(b, string(ev.Kind))

	// Provenance
	putString(b, string(ev.Provenance.DataRights))
	if ev.Provenance.Synthetic {
		b.WriteByte(1)
	} else {
		b.WriteByte(0)
	}
	putString(b, ev.Provenance.LicenseRef)
	putString(b, ev.Provenance.CaptureID)
	putString(b, ev.Provenance.SourceSchemaVersion)
	putUint64(b, uint64(ev.Provenance.Seed))
	putString(b, ev.Provenance.GeneratorVersion)

	// Payload
	if ev.Payload == nil {
		b.WriteByte(0)
	} else {
		b.WriteByte(1)
		p := ev.Payload
		putString(b, p.Currency)
		putString(b, p.PriceUnit)
		putString(b, p.QtyUnit)
		putOptInt64(b, p.LastPaise)
		putOptInt64(b, p.BidPaise)
		putOptInt64(b, p.AskPaise)
		putOptInt64(b, p.BidQty)
		putOptInt64(b, p.AskQty)
		putOptInt64(b, p.TradeQty)
		putOptInt64(b, p.Volume)
		if p.Depth == nil {
			b.WriteByte(0)
		} else {
			b.WriteByte(1)
			var cnt [4]byte
			binary.LittleEndian.PutUint32(cnt[:], uint32(len(p.Depth.Bids)))
			b.Write(cnt[:])
			for _, l := range p.Depth.Bids {
				putUint64(b, uint64(l.PricePaise))
				putUint64(b, uint64(l.QuantityShares))
			}
			binary.LittleEndian.PutUint32(cnt[:], uint32(len(p.Depth.Asks)))
			b.Write(cnt[:])
			for _, l := range p.Depth.Asks {
				putUint64(b, uint64(l.PricePaise))
				putUint64(b, uint64(l.QuantityShares))
			}
		}
		putString(b, p.SessionMsg)
	}

	// Gap
	if ev.Gap == nil {
		b.WriteByte(0)
	} else {
		b.WriteByte(1)
		g := ev.Gap
		putString(b, g.SchemaVersion)
		putString(b, g.GapID)
		putString(b, g.Source)
		putString(b, g.Instrument)
		putString(b, string(g.Reason))
		putOptUint64(b, g.ExpectedSeq)
		putOptUint64(b, g.ObservedSeq)
		putOptUint64(b, g.MissingCount)
		putUint64(b, uint64(g.GapStartTS.UTC().UnixNano()))
		putUint64(b, uint64(g.GapEndTS.UTC().UnixNano()))
		putUint64(b, g.DetectedAtOrdinal)
		putString(b, g.Details)
	}

	putString(b, ev.PrevHash)
	putString(b, ev.RecordHash)
}

type binReader struct {
	b   []byte
	pos int
}

func (r *binReader) readByte() (byte, error) {
	if r.pos >= len(r.b) {
		return 0, domain.NewError(domain.ErrInvalidInput, "unexpected EOF in binary event")
	}
	v := r.b[r.pos]
	r.pos++
	return v, nil
}

func (r *binReader) readUint32() (uint32, error) {
	if r.pos+4 > len(r.b) {
		return 0, domain.NewError(domain.ErrInvalidInput, "unexpected EOF reading uint32")
	}
	v := binary.LittleEndian.Uint32(r.b[r.pos : r.pos+4])
	r.pos += 4
	return v, nil
}

func (r *binReader) readUint64() (uint64, error) {
	if r.pos+8 > len(r.b) {
		return 0, domain.NewError(domain.ErrInvalidInput, "unexpected EOF reading uint64")
	}
	v := binary.LittleEndian.Uint64(r.b[r.pos : r.pos+8])
	r.pos += 8
	return v, nil
}

func (r *binReader) readString() (string, error) {
	n, err := r.readUint32()
	if err != nil {
		return "", err
	}
	if r.pos+int(n) > len(r.b) {
		return "", domain.NewError(domain.ErrInvalidInput, "unexpected EOF reading string")
	}
	s := string(r.b[r.pos : r.pos+int(n)])
	r.pos += int(n)
	return s, nil
}

func (r *binReader) readOptInt64() (*int64, error) {
	flag, err := r.readByte()
	if err != nil {
		return nil, err
	}
	if flag == 0 {
		return nil, nil
	}
	v, err := r.readUint64()
	if err != nil {
		return nil, err
	}
	iv := int64(v)
	return &iv, nil
}

func (r *binReader) readOptUint64() (*uint64, error) {
	flag, err := r.readByte()
	if err != nil {
		return nil, err
	}
	if flag == 0 {
		return nil, nil
	}
	v, err := r.readUint64()
	if err != nil {
		return nil, err
	}
	return &v, nil
}

func (r *binReader) readOptTime() (*time.Time, error) {
	flag, err := r.readByte()
	if err != nil {
		return nil, err
	}
	if flag == 0 {
		return nil, nil
	}
	ns, err := r.readUint64()
	if err != nil {
		return nil, err
	}
	t := time.Unix(0, int64(ns)).UTC()
	return &t, nil
}

func decodeEventBinary(raw []byte) (domain.RecordedEvent, error) {
	r := &binReader{b: raw}
	var ev domain.RecordedEvent
	var err error
	if ev.SchemaVersion, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.ID, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.Ordinal, err = r.readUint64(); err != nil {
		return ev, err
	}
	if ev.EventTS, err = r.readOptTime(); err != nil {
		return ev, err
	}
	recvNS, err := r.readUint64()
	if err != nil {
		return ev, err
	}
	ev.ReceiveTS = time.Unix(0, int64(recvNS)).UTC()
	ingNS, err := r.readUint64()
	if err != nil {
		return ev, err
	}
	ev.IngestTS = time.Unix(0, int64(ingNS)).UTC()
	if ev.SourceSeq, err = r.readOptUint64(); err != nil {
		return ev, err
	}
	if ev.Source, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.Instrument, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.EffectiveDate, err = r.readString(); err != nil {
		return ev, err
	}
	modeStr, err := r.readString()
	if err != nil {
		return ev, err
	}
	ev.ExecutionMode = domain.ExecutionMode(modeStr)
	kindStr, err := r.readString()
	if err != nil {
		return ev, err
	}
	ev.Kind = domain.EventKind(kindStr)

	// Provenance
	drStr, err := r.readString()
	if err != nil {
		return ev, err
	}
	ev.Provenance.DataRights = domain.DataRights(drStr)
	syn, err := r.readByte()
	if err != nil {
		return ev, err
	}
	ev.Provenance.Synthetic = syn != 0
	if ev.Provenance.LicenseRef, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.Provenance.CaptureID, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.Provenance.SourceSchemaVersion, err = r.readString(); err != nil {
		return ev, err
	}
	seedU, err := r.readUint64()
	if err != nil {
		return ev, err
	}
	ev.Provenance.Seed = int64(seedU)
	if ev.Provenance.GeneratorVersion, err = r.readString(); err != nil {
		return ev, err
	}

	// Payload
	hasPayload, err := r.readByte()
	if err != nil {
		return ev, err
	}
	if hasPayload != 0 {
		p := &domain.MarketPayload{}
		if p.Currency, err = r.readString(); err != nil {
			return ev, err
		}
		if p.PriceUnit, err = r.readString(); err != nil {
			return ev, err
		}
		if p.QtyUnit, err = r.readString(); err != nil {
			return ev, err
		}
		if p.LastPaise, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.BidPaise, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.AskPaise, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.BidQty, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.AskQty, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.TradeQty, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		if p.Volume, err = r.readOptInt64(); err != nil {
			return ev, err
		}
		hasDepth, err := r.readByte()
		if err != nil {
			return ev, err
		}
		if hasDepth != 0 {
			d := &domain.Depth{}
			bidCnt, err := r.readUint32()
			if err != nil {
				return ev, err
			}
			if bidCnt > 20 {
				return ev, domain.NewError(domain.ErrInvalidInput, "depth bids exceed limit")
			}
			if bidCnt > 0 {
				d.Bids = make([]domain.Level, bidCnt)
				for i := uint32(0); i < bidCnt; i++ {
					pr, err := r.readUint64()
					if err != nil {
						return ev, err
					}
					qt, err := r.readUint64()
					if err != nil {
						return ev, err
					}
					d.Bids[i] = domain.Level{PricePaise: int64(pr), QuantityShares: int64(qt)}
				}
			}
			askCnt, err := r.readUint32()
			if err != nil {
				return ev, err
			}
			if askCnt > 20 {
				return ev, domain.NewError(domain.ErrInvalidInput, "depth asks exceed limit")
			}
			if askCnt > 0 {
				d.Asks = make([]domain.Level, askCnt)
				for i := uint32(0); i < askCnt; i++ {
					pr, err := r.readUint64()
					if err != nil {
						return ev, err
					}
					qt, err := r.readUint64()
					if err != nil {
						return ev, err
					}
					d.Asks[i] = domain.Level{PricePaise: int64(pr), QuantityShares: int64(qt)}
				}
			}
			p.Depth = d
		}
		if p.SessionMsg, err = r.readString(); err != nil {
			return ev, err
		}
		ev.Payload = p
	}

	// Gap
	hasGap, err := r.readByte()
	if err != nil {
		return ev, err
	}
	if hasGap != 0 {
		g := &domain.GapMarker{}
		if g.SchemaVersion, err = r.readString(); err != nil {
			return ev, err
		}
		if g.GapID, err = r.readString(); err != nil {
			return ev, err
		}
		if g.Source, err = r.readString(); err != nil {
			return ev, err
		}
		if g.Instrument, err = r.readString(); err != nil {
			return ev, err
		}
		reasonStr, err := r.readString()
		if err != nil {
			return ev, err
		}
		g.Reason = domain.GapReason(reasonStr)
		if g.ExpectedSeq, err = r.readOptUint64(); err != nil {
			return ev, err
		}
		if g.ObservedSeq, err = r.readOptUint64(); err != nil {
			return ev, err
		}
		if g.MissingCount, err = r.readOptUint64(); err != nil {
			return ev, err
		}
		gsNS, err := r.readUint64()
		if err != nil {
			return ev, err
		}
		g.GapStartTS = time.Unix(0, int64(gsNS)).UTC()
		geNS, err := r.readUint64()
		if err != nil {
			return ev, err
		}
		g.GapEndTS = time.Unix(0, int64(geNS)).UTC()
		if g.DetectedAtOrdinal, err = r.readUint64(); err != nil {
			return ev, err
		}
		if g.Details, err = r.readString(); err != nil {
			return ev, err
		}
		ev.Gap = g
	}

	if ev.PrevHash, err = r.readString(); err != nil {
		return ev, err
	}
	if ev.RecordHash, err = r.readString(); err != nil {
		return ev, err
	}
	if r.pos != len(r.b) {
		return ev, domain.NewError(domain.ErrInvalidInput, "trailing unread bytes inside binary event")
	}
	return ev, nil
}
