/*
Copyright (c) 2026 Red Hat Inc.

Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with the
License. You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the specific
language governing permissions and limitations under the License.
*/

package subnet

import (
	"context"
	"io"
	"log/slog"

	. "github.com/onsi/ginkgo/v2"
	. "github.com/onsi/gomega"

	"github.com/osac-project/osac/fulfillment-service/internal/config"
	"github.com/osac-project/osac/fulfillment-service/internal/logging"
	"github.com/osac-project/osac/fulfillment-service/internal/terminal"
	"github.com/osac-project/osac/fulfillment-service/internal/testing"
	publicv1 "github.com/osac-project/osac/proto/gen/osac/public/v1"
)

type virtualNetworksServer struct {
	publicv1.UnimplementedVirtualNetworksServer
}

func (s *virtualNetworksServer) List(
	_ context.Context, _ *publicv1.VirtualNetworksListRequest,
) (*publicv1.VirtualNetworksListResponse, error) {
	return publicv1.VirtualNetworksListResponse_builder{
		Items: []*publicv1.VirtualNetwork{
			publicv1.VirtualNetwork_builder{Id: "resolved-vn-id"}.Build(),
		},
	}.Build(), nil
}

type subnetsServer struct {
	publicv1.UnimplementedSubnetsServer
	request *publicv1.SubnetsCreateRequest
}

func (s *subnetsServer) Create(
	_ context.Context, request *publicv1.SubnetsCreateRequest,
) (*publicv1.SubnetsCreateResponse, error) {
	s.request = request
	return publicv1.SubnetsCreateResponse_builder{Object: request.GetObject()}.Build(), nil
}

var _ = Describe("Create subnet", func() {
	It("passes NICo consumer and DPU placement fields to the API", func() {
		server := testing.NewServer()
		DeferCleanup(server.Stop)
		subnets := &subnetsServer{}
		publicv1.RegisterVirtualNetworksServer(server.Registrar(), &virtualNetworksServer{})
		publicv1.RegisterSubnetsServer(server.Registrar(), subnets)
		server.Start()

		logger := slog.New(slog.NewTextHandler(io.Discard, nil))
		settings, err := config.NewSettings().SetLogger(logger).SetDir(GinkgoT().TempDir()).Build()
		Expect(err).NotTo(HaveOccurred())
		settings.SetAddress(server.Address())
		settings.SetPlaintext(true)
		console, err := terminal.NewConsole().SetLogger(logger).SetStdout(io.Discard).SetStderr(io.Discard).Build()
		Expect(err).NotTo(HaveOccurred())
		ctx := logging.LoggerIntoContext(context.Background(), logger)
		ctx = config.SettingsIntoContext(ctx, settings)
		ctx = config.TenantIntoContext(ctx, "tenant-a")
		ctx = terminal.ConsoleIntoContext(ctx, console)

		cmd := Cmd()
		cmd.SetContext(ctx)
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		cmd.SetArgs([]string{
			"--name", "nico-subnet",
			"--virtual-network", "vn-a",
			"--ipv4-cidr", "10.0.1.0/24",
			"--consumer", "nico",
			"--dpu", "MT43244 BlueField-3 integrated ConnectX-7 network controller",
			"--device-instance", "0",
		})

		Expect(cmd.Execute()).To(Succeed())
		Expect(subnets.request).NotTo(BeNil())
		spec := subnets.request.GetObject().GetSpec()
		Expect(spec.GetConsumer()).To(Equal("nico"))
		Expect(spec.GetDpu()).To(Equal("MT43244 BlueField-3 integrated ConnectX-7 network controller"))
		Expect(spec.HasDeviceInstance()).To(BeTrue())
		Expect(spec.GetDeviceInstance()).To(Equal(int32(0)))
	})

	It("rejects a DPU instance without a DPU", func() {
		logger := slog.New(slog.NewTextHandler(io.Discard, nil))
		settings, err := config.NewSettings().SetLogger(logger).SetDir(GinkgoT().TempDir()).Build()
		Expect(err).NotTo(HaveOccurred())
		settings.SetAddress("127.0.0.1:1")
		settings.SetPlaintext(true)
		console, err := terminal.NewConsole().SetLogger(logger).SetStdout(io.Discard).SetStderr(io.Discard).Build()
		Expect(err).NotTo(HaveOccurred())
		ctx := logging.LoggerIntoContext(context.Background(), logger)
		ctx = config.SettingsIntoContext(ctx, settings)
		ctx = terminal.ConsoleIntoContext(ctx, console)

		cmd := Cmd()
		cmd.SetContext(ctx)
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		cmd.SetArgs([]string{
			"--name", "nico-subnet",
			"--virtual-network", "vn-a",
			"--ipv4-cidr", "10.0.1.0/24",
			"--device-instance", "0",
		})

		err = cmd.Execute()
		Expect(err).To(MatchError("--device-instance requires --dpu"))
	})

	It("rejects a non-primary DPU instance", func() {
		logger := slog.New(slog.NewTextHandler(io.Discard, nil))
		settings, err := config.NewSettings().SetLogger(logger).SetDir(GinkgoT().TempDir()).Build()
		Expect(err).NotTo(HaveOccurred())
		settings.SetAddress("127.0.0.1:1")
		settings.SetPlaintext(true)
		console, err := terminal.NewConsole().SetLogger(logger).SetStdout(io.Discard).SetStderr(io.Discard).Build()
		Expect(err).NotTo(HaveOccurred())
		ctx := logging.LoggerIntoContext(context.Background(), logger)
		ctx = config.SettingsIntoContext(ctx, settings)
		ctx = config.TenantIntoContext(ctx, "tenant-a")
		ctx = terminal.ConsoleIntoContext(ctx, console)

		cmd := Cmd()
		cmd.SetContext(ctx)
		cmd.SetOut(io.Discard)
		cmd.SetErr(io.Discard)
		cmd.SetArgs([]string{
			"--name", "nico-subnet",
			"--virtual-network", "vn-a",
			"--ipv4-cidr", "10.0.1.0/24",
			"--consumer", "nico",
			"--dpu", "MT43244 BlueField-3 integrated ConnectX-7 network controller",
			"--device-instance", "1",
		})

		err = cmd.Execute()
		Expect(err).To(MatchError("--device-instance must be 0; only the primary NICo device instance is supported"))
	})
})
