/*
Copyright 2025.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

	http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package controller

import (
	. "github.com/onsi/ginkgo/v2" //nolint:revive,staticcheck
	. "github.com/onsi/gomega"    //nolint:revive,staticcheck

	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/utils/ptr"

	osacv1alpha1 "github.com/osac-project/osac/osac-operator/api/v1alpha1"
)

var _ = Describe("Subnet CEL validation", func() {
	It("creates a NICo Subnet and rejects placement changes", func() {
		deviceInstance := int32(0)
		subnet := &osacv1alpha1.Subnet{
			ObjectMeta: metav1.ObjectMeta{
				GenerateName: "nico-subnet-validation-",
				Namespace:    "default",
			},
			Spec: osacv1alpha1.SubnetSpec{
				VirtualNetwork: "test-vnet-uuid",
				IPv4CIDR:       "10.0.1.0/24",
				Consumer:       "nico",
				DPU:            "MT43244 BlueField-3 integrated ConnectX-7",
				DeviceInstance: ptr.To(deviceInstance),
			},
		}
		Expect(k8sClient.Create(ctx, subnet)).To(Succeed())

		updated := subnet.DeepCopy()
		updated.Spec.Consumer = ""
		err := k8sClient.Update(ctx, updated)
		Expect(apierrors.IsInvalid(err)).To(BeTrue())
		Expect(err.Error()).To(ContainSubstring("consumer, dpu, and deviceInstance are immutable"))

		updated = subnet.DeepCopy()
		updated.Spec.DPU = "different-dpu"
		err = k8sClient.Update(ctx, updated)
		Expect(apierrors.IsInvalid(err)).To(BeTrue())

		updated = subnet.DeepCopy()
		updated.Spec.DeviceInstance = nil
		err = k8sClient.Update(ctx, updated)
		Expect(apierrors.IsInvalid(err)).To(BeTrue())

		Expect(k8sClient.Delete(ctx, subnet)).To(Succeed())
	})
})
