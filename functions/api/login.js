import {authenticate,failure} from '../../cloud_api/shared.js';
export async function onRequestGet({request,env}){try{await authenticate(request,env);return Response.redirect(new URL('/#system',request.url),303)}catch(e){return failure(e)}}
