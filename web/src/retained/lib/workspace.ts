import { runtimeRequest } from './runtime';
import type { ArtifactPreview, DeliveryEvidence, DeliveryProposal, WorkspaceDraft } from './workspaceData';

export * from './workspaceData';

const route=(project:string)=>'/projects/'+encodeURIComponent(project)+'/workspace/drafts';
export const workspaceApi={
  list:(project:string,conversation:string,signal?:AbortSignal)=>runtimeRequest<WorkspaceDraft[]>('/projects/'+encodeURIComponent(project)+'/conversations/'+encodeURIComponent(conversation)+'/workspace-drafts',{signal}),
  create:(project:string,body:{prompt:string;messageId:string;profileId:string;profileRevision:number;shareContent:true;conversationId:string|null;bindingId?:string;parentDraftId?:string})=>runtimeRequest<WorkspaceDraft>(route(project),{body,timeoutMs:40000}),
  get:(project:string,id:string)=>runtimeRequest<WorkspaceDraft>(route(project)+'/'+encodeURIComponent(id)),
  prepare:(project:string,id:string,filename:string)=>runtimeRequest<DeliveryProposal>(route(project)+'/'+encodeURIComponent(id)+'/prepare',{body:{filename}}),
  approve:(project:string,id:string,proposal:DeliveryProposal)=>runtimeRequest<WorkspaceDraft>(route(project)+'/'+encodeURIComponent(id)+'/approve',{body:{filename:proposal.request.filename,approvalSha256:proposal.approvalSha256}}),
  evidence:(project:string,id:string)=>runtimeRequest<DeliveryEvidence>(route(project)+'/'+encodeURIComponent(id)+'/evidence'),
  filePreview:(project:string,thread:string,path:string,sha256:string)=>runtimeRequest<ArtifactPreview>('/projects/'+encodeURIComponent(project)+'/threads/'+encodeURIComponent(thread)+'/artifact-preview',{body:{path,sha256}}),
};
