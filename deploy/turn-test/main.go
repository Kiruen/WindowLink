// This local-only integration fixture exits on stdin EOF or after ten minutes.
package main

import (
	"fmt"
	"io"
	"net"
	"os"
	"time"

	"github.com/pion/turn/v4"
)

func main() {
	secret := os.Getenv("WINDOWLINK_TURN_SECRET")
	if len(secret) < 32 {
		panic("missing temporary test secret")
	}
	locals, err := net.InterfaceAddrs()
	if err != nil {
		panic(err)
	}
	loopback := net.ParseIP("127.0.0.1")
	allow := func(_ net.Addr, peer net.IP) bool {
		for _, addr := range locals {
			if network, ok := addr.(*net.IPNet); ok && network.IP.Equal(peer) {
				return true
			}
		}
		return false
	}
	config := turn.ServerConfig{
		Realm:       "windowlink.test",
		AuthHandler: turn.LongTermTURNRESTAuthHandler(secret, nil),
	}
	gen := &turn.RelayAddressGeneratorStatic{RelayAddress: loopback, Address: "127.0.0.1"}
	var url string
	if len(os.Args) > 1 && os.Args[1] == "--tcp" {
		sock, err := net.Listen("tcp4", "127.0.0.1:0")
		if err != nil {
			panic(err)
		}
		defer sock.Close()
		config.ListenerConfigs = []turn.ListenerConfig{{
			Listener:              sock,
			PermissionHandler:     allow,
			RelayAddressGenerator: gen,
		}}
		url = fmt.Sprintf("turn:%s?transport=tcp", sock.Addr())
	} else {
		sock, err := net.ListenPacket("udp4", "127.0.0.1:0")
		if err != nil {
			panic(err)
		}
		defer sock.Close()
		config.PacketConnConfigs = []turn.PacketConnConfig{{
			PacketConn:            sock,
			PermissionHandler:     allow,
			RelayAddressGenerator: gen,
		}}
		url = fmt.Sprintf("turn:%s?transport=udp", sock.LocalAddr())
	}
	server, err := turn.NewServer(config)
	if err != nil {
		panic(err)
	}
	defer server.Close()
	fmt.Println(url)
	done := make(chan struct{})
	go func() { _, _ = io.Copy(io.Discard, os.Stdin); close(done) }()
	select {
	case <-done:
	case <-time.After(10 * time.Minute):
	}
}
