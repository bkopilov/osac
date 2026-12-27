package controller

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/util/uuid"
	"k8s.io/client-go/util/retry"
	"sigs.k8s.io/controller-runtime/pkg/client"

	"github.com/osac-project/osac/bare-metal-fulfillment-operator/api/v1alpha1"
	opv1alpha1 "github.com/osac-project/osac/osac-operator/api/v1alpha1"
	"github.com/osac-project/osac/osac-operator/pkg/provisioning"
)

const (
	nicoProviderJobLaunchClaimAnnotation = "osac.openshift.io/nico-provider-job-launch-claim"
	nicoProviderJobLaunchClaimTimeout    = 2 * time.Minute
)

type nicoProviderJobLaunchClaim struct {
	ID        string             `json:"id"`
	JobType   opv1alpha1.JobType `json:"jobType"`
	Target    string             `json:"target"`
	ClaimedAt metav1.Time        `json:"claimedAt"`
}

func (r *BareMetalInstanceReconciler) acquireNicoProviderJobLaunchClaim(
	ctx context.Context, bmi *v1alpha1.BareMetalInstance, jobTarget string,
) (*nicoProviderJobLaunchClaim, bool, bool, error) {
	var (
		claim    *nicoProviderJobLaunchClaim
		acquired bool
		resumed  bool
	)
	err := retry.RetryOnConflict(retry.DefaultRetry, func() error {
		latest := bmi.DeepCopy()
		if err := r.apiReaderOrClient().Get(ctx, client.ObjectKeyFromObject(bmi), latest); err != nil {
			return err
		}
		if bmi.UID != latest.UID {
			return fmt.Errorf("BareMetalInstance changed while claiming NICo job launch")
		}
		existing, err := nicoProviderJobLaunchClaimFromObject(latest)
		if err != nil {
			return err
		}
		if existing != nil {
			if existing.JobType != opv1alpha1.JobTypeProvision ||
				existing.Target != jobTarget ||
				time.Now().Before(existing.ClaimedAt.Add(nicoProviderJobLaunchClaimTimeout)) {
				claim = existing
				return nil
			}
			existing.ClaimedAt = metav1.Now()
			claim = existing
			resumed = true
		} else {
			claim = &nicoProviderJobLaunchClaim{
				ID:        string(uuid.NewUUID()),
				JobType:   opv1alpha1.JobTypeProvision,
				Target:    jobTarget,
				ClaimedAt: metav1.Now(),
			}
		}
		encoded, err := json.Marshal(claim)
		if err != nil {
			return fmt.Errorf("encoding NICo provider job launch claim: %w", err)
		}
		annotations := latest.GetAnnotations()
		if annotations == nil {
			annotations = make(map[string]string)
		}
		annotations[nicoProviderJobLaunchClaimAnnotation] = string(encoded)
		latest.SetAnnotations(annotations)
		if err := r.Update(ctx, latest); err != nil {
			return err
		}
		bmi.SetAnnotations(latest.GetAnnotations())
		bmi.SetResourceVersion(latest.GetResourceVersion())
		acquired = true
		return nil
	})
	if err != nil {
		return nil, false, false, err
	}
	return claim, acquired, resumed, nil
}

func (r *BareMetalInstanceReconciler) triggerNicoProvisionWithLaunchClaim(
	ctx context.Context,
	bmi *v1alpha1.BareMetalInstance,
	trigger provisioning.ProvisioningProviderWithExtraVars,
	vars map[string]any,
	jobTarget string,
) (*provisioning.ProvisionResult, *nicoProviderJobLaunchClaim, bool, error) {
	claim, acquired, resumed, err := r.acquireNicoProviderJobLaunchClaim(ctx, bmi, jobTarget)
	if err != nil {
		return nil, nil, true, err
	}
	if !acquired || resumed {
		found, err := r.recoverNicoProviderJobFromClaim(ctx, bmi, claim)
		if err != nil {
			return nil, nil, true, err
		}
		if found {
			if err := r.updateStatusWithRetry(ctx, client.ObjectKeyFromObject(bmi), bmi.Status); err != nil {
				return nil, nil, true, err
			}
			if err := r.releaseNicoProviderJobLaunchClaim(ctx, bmi, claim.ID); err != nil {
				return nil, nil, true, err
			}
			return nil, nil, true, nil
		}
		if !acquired {
			if claim.Target == jobTarget || time.Now().Before(claim.ClaimedAt.Add(nicoProviderJobLaunchClaimTimeout)) {
				return nil, nil, true, nil
			}
			if err := r.releaseNicoProviderJobLaunchClaim(ctx, bmi, claim.ID); err != nil {
				return nil, nil, true, err
			}
			claim, acquired, resumed, err = r.acquireNicoProviderJobLaunchClaim(ctx, bmi, jobTarget)
			if err != nil {
				return nil, nil, true, err
			}
			if !acquired || resumed {
				return nil, nil, true, nil
			}
		}
	}
	runCtx := provisioning.WithAAPJobLaunchID(ctx, claim.ID)
	result, err := trigger.TriggerProvisionWithExtraVars(runCtx, bmi, vars)
	return result, claim, false, err
}

func nicoProviderJobLaunchClaimFromObject(bmi *v1alpha1.BareMetalInstance) (*nicoProviderJobLaunchClaim, error) {
	value := bmi.GetAnnotations()[nicoProviderJobLaunchClaimAnnotation]
	if value == "" {
		return nil, nil
	}
	claim := &nicoProviderJobLaunchClaim{}
	if err := json.Unmarshal([]byte(value), claim); err != nil {
		return nil, fmt.Errorf("invalid NICo provider job launch claim on %s: %w", client.ObjectKeyFromObject(bmi), err)
	}
	if claim.ID == "" || claim.JobType == "" || claim.ClaimedAt.IsZero() {
		return nil, fmt.Errorf("incomplete NICo provider job launch claim on %s", client.ObjectKeyFromObject(bmi))
	}
	return claim, nil
}

func (r *BareMetalInstanceReconciler) releaseNicoProviderJobLaunchClaim(
	ctx context.Context, bmi *v1alpha1.BareMetalInstance, claimID string,
) error {
	return retry.RetryOnConflict(retry.DefaultRetry, func() error {
		latest := bmi.DeepCopy()
		if err := r.apiReaderOrClient().Get(ctx, client.ObjectKeyFromObject(bmi), latest); err != nil {
			return client.IgnoreNotFound(err)
		}
		claim, err := nicoProviderJobLaunchClaimFromObject(latest)
		if err != nil || claim == nil {
			return err
		}
		if claim.ID != claimID {
			return nil
		}
		annotations := latest.GetAnnotations()
		delete(annotations, nicoProviderJobLaunchClaimAnnotation)
		if len(annotations) == 0 {
			annotations = nil
		}
		latest.SetAnnotations(annotations)
		if err := r.Update(ctx, latest); err != nil {
			return err
		}
		bmi.SetAnnotations(latest.GetAnnotations())
		bmi.SetResourceVersion(latest.GetResourceVersion())
		return nil
	})
}

func (r *BareMetalInstanceReconciler) recoverNicoProviderJobFromClaim(
	ctx context.Context, bmi *v1alpha1.BareMetalInstance, claim *nicoProviderJobLaunchClaim,
) (bool, error) {
	recoverer, ok := r.ProvisioningProvider.(provisioning.ProvisioningJobLaunchRecoverer)
	if !ok {
		return false, fmt.Errorf("NICo provider cannot recover job launch %q", claim.ID)
	}
	status, found, err := recoverer.FindJobByLaunchID(ctx, bmi, claim.JobType, claim.ID)
	if err != nil || !found {
		return found, err
	}
	if status.JobID == "" || provisioning.FindJobByID(bmi.Status.ProvisioningJobs, status.JobID) != nil {
		return true, nil
	}
	timestamp := metav1.Now()
	if !status.StartTime.IsZero() {
		timestamp = metav1.NewTime(status.StartTime)
	}
	bmi.Status.ProvisioningJobs = provisioning.AppendJob(bmi.Status.ProvisioningJobs, opv1alpha1.JobStatus{
		JobID:     status.JobID,
		Type:      opv1alpha1.JobTypeProvision,
		State:     status.State,
		Message:   status.MessageWithDetails(),
		Timestamp: timestamp,
		Target:    claim.Target,
	}, provisioning.DefaultMaxJobHistory)
	return true, nil
}
