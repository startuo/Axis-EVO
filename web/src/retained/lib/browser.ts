import { runtimeRequest } from './runtime';
import type { EdgeBinding, EdgeOperation, EdgeProposal, EdgeResult, EdgeStatus } from './browserData';

export * from './browserData';

const post=<T,>(route:string,body:unknown)=>runtimeRequest<T>('/browser/'+route,{body,timeoutMs:35000});
export const edgeApi={
  status:(signal?:AbortSignal)=>runtimeRequest<EdgeStatus>('/browser/status',{signal}),
  prepareStorage:()=>post<EdgeStatus>('prepare-storage',{}),
  connect:()=>post<EdgeStatus>('connect',{}),
  tabs:(instanceId:string)=>post<EdgeOperation>('tabs',{instanceId}),
  bind:(instanceId:string,tabId:number)=>post<EdgeResult>('bind',{instanceId,tabId}),
  observe:(bindingId:string,action:'snapshot'|'read'|'screenshot'|'focus')=>post<EdgeResult>('observe',{bindingId,action}),
  prepareAction:(bindingId:string,action:string,params:Record<string,unknown>)=>post<EdgeProposal>('prepare-action',{bindingId,action,params}),
  approveAction:(proposal:EdgeProposal)=>post<EdgeResult>('approve-action',{proposalId:proposal.id,approvalSha256:proposal.approvalSha256}),
  handoff:(bindingId:string)=>post<{binding:EdgeBinding;handoffRequired:true}>('handoff',{bindingId}),
};
